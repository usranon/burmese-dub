"""Operation 2: translated SRT -> per-subtitle TTS -> time-fit -> sample-accurate assembly."""
import array
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import ui
from .config import (LANGS, MEDIA_EXTS, SAMPLE_RATE, WORK_DIR, ensure_dirs, lang_name, load_settings,
                     save_settings)
from .media import ToolError, atempo_filter, concat_to_wav, ffmpeg, probe_duration
from .srt_tools import (autofix, compare_with_original, fmt_ts, load_srt, validate, write_srt)
from .tts import clean_text, get_engines, split_text

GUARD = 0.02       # seconds kept free before the next clip starts
MIN_AVAIL = 0.25   # never compute speed against a window shorter than this


# --------------------------------------------------------------------------- speed logic
def decide_speed(dur, avail, hard, max_speed, collision_max):
    """Return (speed, status).

    dur   : natural duration of the trimmed TTS clip
    avail : time between this subtitle's start and its end (or next start if sooner)
    hard  : time between this subtitle's start and the next clip's start (gap may be borrowed)

    status: ok       - fits at natural speed (rest stays silent, never stretched)
            fit      - sped up (<= max_speed) to fit inside the subtitle interval
            long     - needs more than max_speed; played at max_speed, runs into the silent gap
            pushed   - would hit the next clip; sped up further (<= collision_max)
            overlap  - still collides with the next clip even at collision_max (will be mixed)
    """
    need = dur / avail
    if need <= 1.0:
        return 1.0, "ok"
    if need <= max_speed:
        return need, "fit"
    speed, status = max_speed, "long"
    if dur / speed > hard:
        speed = max(speed, min(dur / hard, collision_max))
        status = "pushed" if dur / speed <= hard + 1e-6 else "overlap"
    return speed, status


# --------------------------------------------------------------------------- manifest (resume)
class Manifest:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.clips = {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                self.clips = json.load(f).get("clips", {})
        except (OSError, ValueError):
            pass

    def update(self, pos, **kw):
        with self.lock:
            self.clips.setdefault(str(pos), {}).update(kw)

    def save(self):
        with self.lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"clips": self.clips}, f)
            os.replace(tmp, self.path)


def _hash(engine, voice, text):
    return hashlib.sha1(("%s|%s|%s" % (engine.name, voice, text)).encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------- TTS stage
def synth_clip(engine, voice, text, raw_path):
    part = raw_path + ".part"
    chunks = split_text(text, engine.max_chars)
    if len(chunks) == 1:
        engine.synth(chunks[0], voice, part)
    else:
        files = []
        try:
            for k, ch in enumerate(chunks):
                f = "%s.p%d" % (raw_path, k)
                engine.synth(ch, voice, f)
                files.append(f)
            concat_to_wav(files, part, SAMPLE_RATE)
        finally:
            for f in files:
                if os.path.exists(f):
                    os.remove(f)
    if not os.path.isfile(part) or os.path.getsize(part) == 0:
        raise RuntimeError("engine produced an empty file")
    os.replace(part, raw_path)


def generate_clips(items, engine, voice, wd, man):
    """items: [(pos, text)]. Skips clips that already exist for the same text+voice. Returns failures."""
    raw_dir = os.path.join(wd, "raw")
    os.makedirs(raw_dir, exist_ok=True)
    todo, done = [], 0
    for pos, text in items:
        h = _hash(engine, voice, text)
        raw = os.path.join(raw_dir, "%04d.raw" % pos)
        e = man.clips.get(str(pos), {})
        if e.get("hash") == h and os.path.isfile(raw) and os.path.getsize(raw) > 0:
            done += 1
        else:
            todo.append((pos, text, h, raw))
    total = len(items)
    if done:
        print("Resuming: %d of %d clips already generated." % (done, total))
    if not todo:
        return []

    def job(pos, text, h, raw):
        last = None
        for attempt in range(3):
            try:
                synth_clip(engine, voice, text, raw)
                return pos, h, None
            except Exception as ex:  # network hiccup, rate limit ...
                last = ex
                time.sleep(1.5 * (attempt + 1))
        return pos, h, "%s: %s" % (type(last).__name__, str(last)[:150])

    failed, ok = [], 0
    ui.bar("TTS", done, total)
    ex = ThreadPoolExecutor(max_workers=engine.workers)
    futs = [ex.submit(job, *t) for t in todo]
    try:
        for n, f in enumerate(as_completed(futs), 1):
            pos, h, err = f.result()
            if err:
                failed.append((pos, err))
                if ok == 0 and len(failed) >= 5:
                    raise ToolError("The first 5 clips all failed - stopping.\nLast error: %s\n"
                                    "Check your internet connection / engine install (see README troubleshooting)."
                                    % err)
            else:
                ok += 1
                done += 1
                man.update(pos, hash=h)
                if ok % 10 == 0:
                    man.save()
            ui.bar("TTS", done, total, "failed: %d" % len(failed))
        if done >= total:
            ui.bar("TTS", total, total)
    except KeyboardInterrupt:
        print("\nInterrupted - finished clips are kept. Run option 2 again to resume.")
        raise
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
        man.save()
    return failed


# --------------------------------------------------------------------------- adjust stage
def _trim_to_wav(raw, out, sr):
    """Decode, strip leading/trailing silence (TTS engines add 100-300 ms), mono 16-bit."""
    sil = "silenceremove=start_periods=1:start_duration=0.02:start_threshold=-50dB"
    ffmpeg(["-i", raw, "-af", "%s,areverse,%s,areverse" % (sil, sil), "-ar", str(sr), "-ac", "1",
            "-c:a", "pcm_s16le", out], "trimming clip")
    if probe_duration_safe(out) < 0.05:      # very quiet clip: don't risk deleting it
        ffmpeg(["-i", raw, "-ar", str(sr), "-ac", "1", "-c:a", "pcm_s16le", out], "decoding clip")


def probe_duration_safe(path):
    try:
        return probe_duration(path)
    except ToolError:
        return 0.0


def adjust_clips(plan, wd, sr, max_speed, collision_max, man, fixed=None):
    """fixed: play EVERY clip at exactly this speed (e.g. 1.3) instead of fitting per clip."""
    os.makedirs(os.path.join(wd, "trim"), exist_ok=True)
    os.makedirs(os.path.join(wd, "adj"), exist_ok=True)
    for k, p in enumerate(plan, 1):
        pos = p["pos"]
        key = "%s|%.3f|%.3f|%s|%s|%d|%s" % (p["hash"], p["avail"], p["hard"], max_speed, collision_max, sr, fixed)
        e = man.clips.get(str(pos), {})
        if e.get("adj_key") == key and os.path.isfile(e.get("adj", "")):
            p.update(speed=e["speed"], status=e["status"], dur_raw=e["dur_raw"],
                     dur_final=e["dur_final"], adj=e["adj"])
        else:
            trim = os.path.join(wd, "trim", "%04d.wav" % pos)
            _trim_to_wav(p["raw"], trim, sr)
            dur = probe_duration(trim)
            speed, status = (fixed, "fixed") if fixed else decide_speed(dur, p["avail"], p["hard"], max_speed, collision_max)
            adj = trim
            if speed > 1.003:
                adj = os.path.join(wd, "adj", "%04d.wav" % pos)
                ffmpeg(["-i", trim, "-af", atempo_filter(speed), "-ar", str(sr), "-ac", "1",
                        "-c:a", "pcm_s16le", adj], "time-stretching clip")
            final = probe_duration(adj)
            p.update(speed=speed, status=status, dur_raw=dur, dur_final=final, adj=adj)
            man.update(pos, adj_key=key, adj=adj, speed=speed, status=status, dur_raw=dur, dur_final=final)
        if k % 20 == 0:
            man.save()
        ui.bar("Fit", k, len(plan))
    man.save()


# --------------------------------------------------------------------------- assembly
def _read_wav(path, sr):
    with wave.open(path, "rb") as r:
        if r.getnchannels() != 1 or r.getsampwidth() != 2 or r.getframerate() != sr:
            raise ToolError("Unexpected clip format in %s" % path)
        a = array.array("h")
        a.frombytes(r.readframes(r.getnframes()))
    if sys.byteorder == "big":
        a.byteswap()
    return a


def _mix(a, b):
    if not a:
        return b
    if len(a) < len(b):
        a, b = b, a
    out = array.array("h", a)
    for i, v in enumerate(b):
        x = out[i] + v
        out[i] = 32767 if x > 32767 else (-32768 if x < -32768 else x)
    return out


def assemble(items, total, sr, out_path):
    """Stream clips into one WAV of EXACTLY `total` samples.

    items: [(start_sample, wav_path)] sorted by start. Each clip is written at its own start
    sample; nothing is ever shifted. Only the (short) clip currently being placed is in RAM.
    Returns stats dict.
    """
    stats = {"overlaps": 0, "truncated": 0, "skipped": 0}
    zeros = bytes(2 * 65536)
    big = sys.byteorder == "big"
    with wave.open(out_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        state = {"cursor": 0, "carry": array.array("h")}

        def put(arr):
            if big:
                arr = array.array("h", arr)
                arr.byteswap()
            w.writeframes(arr.tobytes())

        def put_zeros(n):
            while n > 0:
                k = min(n, 65536)
                w.writeframes(zeros[:2 * k])
                n -= k

        def flush(pos):
            n = pos - state["cursor"]
            if n <= 0:
                return
            carry = state["carry"]
            take = min(n, len(carry))
            if take:
                put(carry[:take])
            if n > take:
                put_zeros(n - take)
            state["carry"] = carry[take:]
            state["cursor"] = pos

        for k, (start, path) in enumerate(items, 1):
            if start >= total:
                stats["skipped"] += 1
                continue
            flush(start)
            data = _read_wav(path, sr)
            if len(state["carry"]) > 0:
                stats["overlaps"] += 1
            state["carry"] = _mix(state["carry"], data)
            if k % 25 == 0 or k == len(items):
                ui.bar("Assemble", k, len(items))
        remaining = total - state["cursor"]
        if len(state["carry"]) > remaining:
            stats["truncated"] = len(state["carry"]) - remaining
            state["carry"] = state["carry"][:remaining]
        flush(total)
    return stats


def finalize(dub_wav, out_path, fmt, orig_path, orig_dur, bg_vol, sr):
    D = "%.6f" % orig_dur
    if fmt == "wav" and not bg_vol:
        shutil.move(dub_wav, out_path)
        return
    codec = ["-c:a", "libmp3lame", "-b:a", "96k"] if fmt == "mp3" else ["-c:a", "pcm_s16le"]
    if not bg_vol:
        ffmpeg(["-i", dub_wav, "-af", "apad=whole_dur=%s" % D, "-t", D] + codec + [out_path], "encoding output")
        return
    base = ("[1:a:0]aresample=%d,aformat=channel_layouts=mono,volume=%.3f[b];"
            "[0:a]aformat=channel_layouts=mono[d];[d][b]amix=inputs=2:duration=first%s,apad=whole_dur=%s[o]")
    last = None
    for norm in (":normalize=0", ""):
        try:
            ffmpeg(["-i", dub_wav, "-i", orig_path, "-filter_complex", base % (sr, bg_vol, norm, D),
                    "-map", "[o]", "-t", D] + codec + [out_path], "mixing background audio")
            return
        except ToolError as e:
            last = e
    raise last


# --------------------------------------------------------------------------- report
def write_report(path, flagged, max_speed, lang):
    lines = ["DUBBING REPORT - subtitles that could not fit perfectly", "=" * 56, ""]
    for f in flagged:
        lines += ["#%s  %s --> %s   [%s]" % (f["index"], fmt_ts(f["start"]), fmt_ts(f["end"]), f["status"]),
                  "   window %.2fs, speech %.2fs -> needs %.2fx (cap %.2fx), played at %.2fx"
                  % (f["avail"], f["dur_raw"], f["dur_raw"] / f["avail"], max_speed, f["speed"]),
                  "   shorten to about %d characters" % f["target_chars"],
                  "   %s" % f["text"], ""]
    lines += ["-" * 56, "Paste this into Gemini with the entries above, then replace those entries in your",
              "translated SRT and run option 2 again (only changed lines are regenerated):", "",
              "Rewrite the dialogue of these subtitle entries in %s so each is shorter (about the target "
              "character count) while keeping the meaning. Keep the numbering and timestamps unchanged "
              "and return a valid SRT with only these entries." % lang_name(lang)]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


# --------------------------------------------------------------------------- interactive helpers
def choose_language(st):
    print("\nTarget language (the language of your translated SRT):")
    for i in range(0, len(LANGS), 2):
        row = "  %2d. %-18s" % (i + 1, "%s (%s)" % (LANGS[i][1], LANGS[i][0]))
        if i + 1 < len(LANGS):
            row += "%2d. %s (%s)" % (i + 2, LANGS[i + 1][1], LANGS[i + 1][0])
        print(row)
    while True:
        s = ui.ask("Number or language code", st.get("lang", "en")).strip().lower()
        if s.isdigit() and 1 <= int(s) <= len(LANGS):
            return LANGS[int(s) - 1][0]
        if re.match(r"^[a-z]{2,3}(-[a-z0-9]{2,4})?$", s):
            return s.split("-")[0]
        print("  Enter a list number or a code such as 'my' or 'hi'.")


def choose_engine(st):
    engines = get_engines()
    labels = []
    for e in engines:
        ok, hint = e.available()
        labels.append(e.label + ("" if ok else "   [NOT INSTALLED: %s]" % hint))
    names = [e.name for e in engines]
    d = names.index(st["engine"]) if st.get("engine") in names else 0
    while True:
        i = ui.choose("TTS engine", labels, default=d)
        ok, hint = engines[i].available()
        if ok:
            return engines[i]
        print("  That engine is not installed. Run: %s" % hint)


def choose_voice(engine, lang, st):
    print("\nLoading voices for '%s' ..." % lang)
    voices = engine.voices(lang)
    key = "%s:%s" % (engine.name, lang)
    last = st.get("voices", {}).get(key)
    ids = [v[0] for v in voices]
    d = ids.index(last) if last in ids else 0
    if last not in ids:
        for pref in ("en-US-AriaNeural", "my-MM-NilarNeural"):
            if pref in ids:
                d = ids.index(pref)
    if len(voices) == 1:
        print("Voice: %s" % voices[0][1])
        return voices[0][0]
    i = ui.choose("Voice", [v[1] for v in voices], default=d)
    return voices[i][0]


def validate_loop(srt_path, orig_dur, orig_srt):
    while True:
        cues, issues = load_srt(srt_path)
        issues = issues + validate(cues, orig_dur)
        if orig_srt and cues:
            ocues, _ = load_srt(orig_srt)
            issues += compare_with_original(ocues, cues)
        errors = [i for i in issues if i.level == "error"]
        warns = [i for i in issues if i.level == "warn"]
        print("\nSRT check: %d entries, %d error(s), %d warning(s)." % (len(cues), len(errors), len(warns)))
        for lst, tag in ((errors, "ERROR"), (warns, "warning")):
            for i in lst[:12]:
                print("  [%s] %s: %s" % (tag, i.where, i.msg))
            if len(lst) > 12:
                print("  ... %d more %s(s)" % (len(lst) - 12, tag))
        if not issues:
            return cues, srt_path
        opts = ["Re-check (after editing the file elsewhere)",
                "Auto-fix order / numbering / durations and save a *_fixed.srt copy",
                "Continue anyway" + ("" if not errors else "  (not possible while errors remain)"),
                "Cancel"]
        c = ui.choose("The SRT has problems:", opts, default=0 if errors else 2)
        if c == 0:
            continue
        if c == 1:
            fixed = autofix(cues)
            srt_path = os.path.splitext(srt_path)[0].replace("_fixed", "") + "_fixed.srt"
            write_srt(fixed, srt_path)
            print("Saved: %s" % srt_path)
            continue
        if c == 2:
            if errors:
                print("Fix the errors first (option 1 or 2).")
                continue
            return cues, srt_path
        return None, srt_path


# --------------------------------------------------------------------------- main flow
def run_sync():
    st = load_settings()
    print("\n--- Synchronize translated SRT with original audio ---")
    orig = ui.pick_file("Step 1/4: select the ORIGINAL audio/video (timing reference)", MEDIA_EXTS)
    if not orig:
        return
    orig_dur = probe_duration(orig)
    print("Original duration: %.3f s (%s)" % (orig_dur, fmt_ts(orig_dur)))
    srt = ui.pick_file("Step 2/4: select the TRANSLATED SRT", {".srt"}, start=os.path.dirname(orig))
    if not srt:
        return
    lang = choose_language(st)
    engine = choose_engine(st)
    voice = choose_voice(engine, lang, st)

    stem = os.path.splitext(orig)[0]
    orig_srt = stem + ".srt" if os.path.isfile(stem + ".srt") and os.path.abspath(stem + ".srt") != os.path.abspath(srt) else None
    cues, srt = validate_loop(srt, orig_dur, orig_srt)
    if not cues:
        return

    max_speed, collision_max = st["max_speed"], st["collision_max"]
    fmt, bg = st["out_format"], st["bg_volume"]
    if ui.yes_no("\nChange advanced options? (speed limit %.2fx, output %s, background audio %s)"
                 % (max_speed, fmt.upper(), "on" if bg else "off"), False):
        max_speed = ui.ask_float("Preferred max speed-up (1.0-2.0)", max_speed, 1.0, 2.0)
        collision_max = ui.ask_float("Emergency max speed, only used to avoid hitting the next clip (1.0-2.5)",
                                     max(collision_max, max_speed), max_speed, 2.5)
        fmt = ["wav", "mp3"][ui.choose("Output format", ["WAV (lossless, big)", "MP3 (small)"],
                                       default=0 if fmt == "wav" else 1)]
        bg = ui.ask_float("Original audio kept quietly in background, 0 = off (volume 0-1)", bg, 0.0, 1.0)

    sr = SAMPLE_RATE
    out_path = "%s_dubbed_%s.%s" % (stem, lang, fmt)

    # ---- build the plan (which subtitles have speech, what window each one has)
    audible, silent, skipped = [], [], []
    for pos, c in enumerate(cues, 1):
        t = clean_text(c.text)
        if not t:
            silent.append(c.index)
        elif c.start >= orig_dur:
            skipped.append(c.index)
        else:
            audible.append((pos, c, t))
    audible.sort(key=lambda x: x[1].start)
    if not audible:
        raise ToolError("There is no speakable text in this SRT.")

    wname = re.sub(r"[^\w.-]+", "_", "%s__%s__%s" % (os.path.splitext(os.path.basename(srt))[0], engine.name, voice))[:80]
    wname += "_" + hashlib.sha1(os.path.abspath(srt).encode("utf-8")).hexdigest()[:6]
    wd = os.path.join(WORK_DIR, wname)
    os.makedirs(wd, exist_ok=True)
    ensure_dirs()
    need_mb = (orig_dur * sr * 2 * 2) / 1e6
    free_mb = shutil.disk_usage(wd).free / 1e6
    if free_mb < need_mb + 200:
        print("Warning: only %.0f MB free; this job may need ~%.0f MB." % (free_mb, need_mb + 200))
    man = Manifest(os.path.join(wd, "manifest.json"))

    # ---- Step: TTS (one clip per subtitle, resumable)
    print("\nStep 3/4: generating %d speech clips (%s, %s) ..." % (len(audible), engine.name, voice))
    items = [(pos, t) for pos, c, t in audible]
    while True:
        failed = generate_clips(items, engine, voice, wd, man)
        if not failed:
            break
        print("\n%d clip(s) failed, e.g. #%s: %s" % (len(failed), failed[0][0], failed[0][1]))
        if not ui.yes_no("Retry the failed clips now?", True):
            print("Progress is saved in:\n  %s\nRun option 2 again with the same SRT + voice to resume." % wd)
            return
    missing = [pos for pos, _ in items if not os.path.isfile(os.path.join(wd, "raw", "%04d.raw" % pos))]
    if missing:
        raise ToolError("Missing clips for subtitle positions: %s" % missing[:10])

    # ---- Step: fit durations
    print("\nStep 4/4: fitting clips into their time windows ...")
    plan = []
    for k, (pos, c, t) in enumerate(audible):
        nxt = audible[k + 1][1].start if k + 1 < len(audible) else orig_dur
        avail = max(min(c.end, nxt - GUARD, orig_dur - GUARD) - c.start, MIN_AVAIL)
        hard = max(nxt - GUARD - c.start, MIN_AVAIL)
        plan.append({"pos": pos, "cue": c, "text": t, "hash": _hash(engine, voice, t),
                     "raw": os.path.join(wd, "raw", "%04d.raw" % pos), "avail": avail, "hard": hard})
    adjust_clips(plan, wd, sr, max_speed, collision_max, man)

    # ---- assemble
    total = int(round(orig_dur * sr))
    asm = os.path.join(wd, "assembled.wav")
    items_a = sorted(((int(round(p["cue"].start * sr)), p["adj"]) for p in plan), key=lambda x: x[0])
    stats = assemble(items_a, total, sr, asm)
    finalize(asm, out_path, fmt, orig, orig_dur, bg, sr)
    final_dur = probe_duration(out_path)

    # ---- report
    flagged = []
    for p in plan:
        if p["status"] in ("long", "pushed", "overlap"):
            flagged.append({"index": p["cue"].index, "start": p["cue"].start, "end": p["cue"].end,
                            "avail": p["avail"], "dur_raw": p["dur_raw"], "speed": p["speed"],
                            "status": p["status"], "text": p["text"],
                            "target_chars": max(1, int(len(p["text"]) * p["avail"] * max_speed / p["dur_raw"]))})
    adjusted = sum(1 for p in plan if p["speed"] > 1.003)
    speech = sum(p["dur_final"] for p in plan)
    print("\n================ RESULT ================")
    print("Original audio duration : %.3f s" % orig_dur)
    print("Total translated speech : %.3f s" % speech)
    print("Subtitles processed     : %d (silent/empty: %d, beyond audio end: %d)" % (len(plan), len(silent), len(skipped)))
    print("Clips sped up           : %d" % adjusted)
    print("Clips over max speed    : %d (cap %.2fx)" % (len(flagged), max_speed))
    print("Clips overlapping next  : %d" % sum(1 for p in plan if p["status"] == "overlap"))
    print("Final audio duration    : %.3f s%s" % (final_dur, "" if abs(final_dur - orig_dur) < 0.05 else "   (MP3 encoder padding)"))
    print("Output file             : %s" % out_path)
    if stats["truncated"]:
        print("WARNING: the last clip ran %.2f s past the end of the audio and was cut."
              % (stats["truncated"] / float(sr)))
    if flagged:
        rep = "%s_dubbed_%s_report.txt" % (stem, lang)
        write_report(rep, flagged, max_speed, lang)
        print("\n%d subtitle(s) could not fit perfectly. Nothing was cut; see the report (with a ready-made\n"
              "Gemini prompt to shorten them):\n  %s" % (len(flagged), rep))
    print("========================================")

    st.update(lang=lang, engine=engine.name, max_speed=max_speed, collision_max=collision_max,
              out_format=fmt, bg_volume=bg)
    st.setdefault("voices", {})["%s:%s" % (engine.name, lang)] = voice
    save_settings(st)
    if ui.yes_no("\nDelete temporary clips to free storage?", True):
        shutil.rmtree(wd, ignore_errors=True)
    else:
        print("Kept in %s (a re-run with the same SRT + voice reuses them)." % wd)
