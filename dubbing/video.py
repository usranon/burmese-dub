"""Dub a VIDEO.

Original sound is removed and replaced by the dubbed voice (every clip at VOICE_SPEED).
Picture timing:
  * a sentence that is longer than the gap to the next sentence  -> the PICTURE is slowed for that stretch
    (up to MAX_SLOW, then the last frame is held) so the next sentence still starts with its own scene
  * SILENT parts (nobody speaks): up to 5 s -> picture 1.3x faster, over 5 s -> 1.5x faster
  * look: a rounded blur box hides the original captions, the dubbed caption is burned in (both adjustable)
  * mirror (on by default): the finished timeline is cut into random 1.5-2 min clips, clips 1, 3, 5 ... flipped
The video is rendered in short pieces (exact frame counts, so the dub never drifts) and then joined.
"""
import hashlib
import os
import random
import re
import shutil

from . import stt, ui
from .config import SAMPLE_RATE, VIDEO_EXTS, WORK_DIR, ensure_dirs, load_settings, save_settings
from . import look as lk
from .media import ToolError, ffmpeg_progress, probe_duration, video_fps, video_size
from .srt_tools import autofix, fmt_ts, load_srt, validate
from .sync import GUARD, Manifest, _hash, adjust_clips, assemble, generate_clips, validate_loop
from .tts import EdgeEngine, clean_text

VOICES = {
    "en": [("en-US-GuyNeural", "Male - Guy (American English)"),
           ("en-US-AriaNeural", "Female - Aria (American English)")],
    "my": [("my-MM-ThihaNeural", "Male - Thiha (Burmese)"),
           ("my-MM-NilarNeural", "Female - Nilar (Burmese)")],
}
VOICE_SPEED = 1.25            # every dubbed clip, not configurable
MAX_SLOW = 2.0               # picture slow-down limit for sentences that do not fit (2 = half speed)
PRESET, CRF = "veryfast", 24  # fixed encoding choice: good quality, fast on phones
PAD = 0.15                   # natural pause kept at normal speed after each sentence before a silent part starts
MIN_MUTE = 0.5               # silent parts shorter than this are left alone
MIN_REGION = 0.2             # a gap shorter than this cannot be slowed down meaningfully
MIN_EXTRA = 0.04             # ignore overruns shorter than ~1 frame
MIRROR_MIN, MIRROR_MAX = 90.0, 120.0   # mirror clip length range in seconds (1.5 to 2 minutes)
CHUNK = 60.0                 # render piece length when not mirroring


# --------------------------------------------------------------------------- timeline maths
def mute_rate(length):
    """Picture speed-up for a silent part of `length` seconds: up to 5 s -> 1.3x, longer -> 1.5x."""
    return 1.3 if length <= 5.0 else 1.5


def plan_timeline(plan, dur, max_slow):
    """plan: sorted by start; each entry has p['cue'].start and p['dur_final'] (seconds of speech).

    Returns (segments, total_new). Segments cover the ORIGINAL video 0..dur in order:
        a, b   - range of the original video
        f      - multiplier on its duration (1 = normal, >1 slowed, <1 sped up)
        hold   - seconds of frozen last frame appended
        kind   - speech | mute | slow
    Adds to each plan entry: new_start (start of that sentence on the NEW timeline), extra, region.
    """
    segs, state = [], {"t": 0.0}

    def add(a, b, f=1.0, hold=0.0, kind="speech"):
        if b - a <= 1e-6 and hold <= 1e-6:
            return
        segs.append({"a": a, "b": b, "f": f, "hold": hold, "kind": kind})
        state["t"] += (b - a) * f + hold

    def add_mute(a, b):
        length = b - a
        if length <= 1e-6:
            return
        if length < MIN_MUTE:
            add(a, b)
        else:
            add(a, b, 1.0 / mute_rate(length), 0.0, "mute")

    n = len(plan)
    if n and plan[0]["cue"].start > 0:
        add_mute(0.0, plan[0]["cue"].start)            # silence before the first sentence
    for k, p in enumerate(plan):
        s = p["cue"].start
        nxt = plan[k + 1]["cue"].start if k + 1 < n else dur
        region = nxt - s
        p["new_start"], p["region"], p["extra"] = state["t"], region, 0.0
        if region < MIN_REGION:
            add(s, nxt)                                 # sentences start almost together
            continue
        need = p["dur_final"] + GUARD
        extra = need - region
        if extra >= MIN_EXTRA:                          # does not fit: slow the picture
            f = min((region + extra) / region, max_slow)
            hold = max(0.0, (region + extra) - region * f)
            add(s, nxt, f, hold, "slow")
            p["extra"] = extra
        elif extra > 0:
            add(s, nxt)                                 # overrun smaller than one frame
        else:
            end = min(s + p["dur_final"] + PAD, nxt)
            add(s, end)                                 # the sentence itself: normal speed
            add_mute(end, nxt)                          # then the silent part
    return segs, state["t"]


def timeline_stats(segs):
    saved = sum((g["b"] - g["a"]) * (1 - g["f"]) for g in segs if g["kind"] == "mute")
    added = sum((g["b"] - g["a"]) * (g["f"] - 1) + g["hold"] for g in segs if g["kind"] == "slow")
    return sum(1 for g in segs if g["kind"] == "mute"), saved, sum(1 for g in segs if g["kind"] == "slow"), added


def build_windows(total, mirror, rng=None):
    """Cut the NEW timeline into render pieces: [(t0, t1, flip)].
    Mirror on: random 90-120 s clips, clips 1, 3, 5 ... flipped. Mirror off: plain 60 s pieces."""
    rng = rng or random.Random()
    wins, t = [], 0.0
    while t < total - 1e-6:
        length = rng.uniform(MIRROR_MIN, MIRROR_MAX) if mirror else CHUNK
        wins.append([t, min(t + length, total)])
        t += length
    if len(wins) > 1 and wins[-1][1] - wins[-1][0] < 15.0:     # no tiny leftover clip
        wins[-2][1] = wins[-1][1]
        wins.pop()
    return [(a, b, bool(mirror) and i % 2 == 0) for i, (a, b) in enumerate(wins)]


def _spans(segs):
    out, t = [], 0.0
    for g in segs:
        v = (g["b"] - g["a"]) * g["f"]
        out.append((t, t + v, t + v + g["hold"]))
        t += v + g["hold"]
    return out


def clip_segments(segs, t0, t1):
    """The part of the segment list that lies inside new-timeline window [t0, t1]."""
    res = []
    for g, (ns, ve, ne) in zip(segs, _spans(segs)):
        if ne <= t0 + 1e-9 or ns >= t1 - 1e-9:
            continue
        vs, vend = max(ns, t0), min(ve, t1)
        hold = max(0.0, min(ne, t1) - max(ve, t0))
        if vend - vs > 1e-6:
            res.append({"a": g["a"] + (vs - ns) / g["f"], "b": g["a"] + (vend - ns) / g["f"],
                        "f": g["f"], "hold": hold})
        elif hold > 1e-6:                                 # window starts inside a frozen-frame hold
            b = g["b"]
            a = max(g["a"], b - 0.05)
            res.append({"a": a, "b": b, "f": 1.0, "hold": max(0.0, hold - (b - a))})
    return res


# --------------------------------------------------------------------------- rendering
NO_LOOK = lk.sanitize({"blur": {"enabled": False}, "caption": {"enabled": False}})


def chunk_graph(segs, origin, fps, post=""):
    lines, labels = [], []
    for k, g in enumerate(segs):
        c = "[0:v:0]trim=start=%.6f:end=%.6f,setpts=PTS-STARTPTS" % (g["a"] - origin, g["b"] - origin)
        if abs(g["f"] - 1.0) > 1e-4:
            c += ",setpts=%.6f*PTS" % g["f"]
        if g["hold"] > 0.001:
            c += ",tpad=stop_mode=clone:stop_duration=%.6f" % g["hold"]
        lines.append(c + "[v%d]" % k)
        labels.append("[v%d]" % k)
    end = "vb" if post else "v"
    tail = "fps=%s,tpad=stop_mode=clone:stop_duration=2[%s]" % (fps, end)
    if len(segs) == 1:
        lines.append("%s%s" % (labels[0], tail))
    else:
        lines.append("%sconcat=n=%d:v=1:a=0,%s" % ("".join(labels), len(segs), tail))
    if post:
        lines.append(post)
    return ";\n".join(lines)


def _fps_value(fps):
    num, _, den = str(fps).partition("/")
    return float(num) / float(den or 1)


def render(video, dub_wav, out_path, segments, total, fps, preset, crf, wd, windows,
           look=None, captions=None, size=None, lang="en"):
    """Render every window to a short MP4 (exact frame count), join them, add the dub audio.
    look/captions/size: optional rounded blur box + burned-in captions (see look.py)."""
    fv = _fps_value(fps)
    look = lk.sanitize(look) if look else NO_LOOK
    W, H = size or (0, 0)
    blur_on = bool(look["blur"]["enabled"] and W)
    cap_on = bool(look["caption"]["enabled"] and captions and W)
    geo = lk.blur_geometry(look, W, H) if blur_on else None
    if blur_on:
        lk.write_mask(os.path.join(wd, "blur_mask.png"), geo["w"], geo["h"], geo["r"])
    fdir, _ = lk.pick_font(lang)
    look = dict(look, blur=dict(look["blur"], enabled=blur_on), caption=dict(look["caption"], enabled=cap_on))
    state = {"opt": None, "fallback": False}
    base, chunks, frames_done = 0.0, [], 0
    for idx, (t0, t1, flip) in enumerate(windows):
        f1 = int(round(t1 * fv)) if idx < len(windows) - 1 else int(round(total * fv))
        n = f1 - frames_done
        if n <= 0:
            continue
        w0, w1 = frames_done / fv, f1 / fv
        segs = clip_segments(segments, w0, w1)
        if not segs:
            continue
        origin = segs[0]["a"]
        ass_name = None
        if cap_on:
            ass_name = "captions_%03d.ass" % idx
            lk.write_ass(os.path.join(wd, ass_name), [c for c in captions if c.end > w0 and c.start < w1],
                         w0, W, H, look, lang)
        post = lk.post_chain(look, geo, flip, ass_name, fdir)
        script = os.path.join(wd, "graph_%03d.txt" % idx)
        with open(script, "w", encoding="utf-8") as f:
            f.write(chunk_graph(segs, origin, fps, post))
        out = os.path.join(wd, "piece_%03d.mp4" % idx)
        span = segs[-1]["b"] - origin
        chunk_len = n / fv
        cb = lambda sec, b0=base, cl=chunk_len: ui.bar("Video", b0 + min(sec, cl), total)
        inputs = ["-ss", "%.6f" % origin, "-t", "%.3f" % (span + 1.0), "-i", video]
        if blur_on:
            inputs += ["-loop", "1", "-framerate", str(fps), "-i", "blur_mask.png"]
        last = None
        for opt in ([state["opt"]] if state["opt"] else ["-filter_complex_script", "-/filter_complex"]):
            for fb in ([state["fallback"]] if state["opt"] else [False, True]):
                try:
                    enc = ["-c:v", "mpeg4", "-q:v", "4"] if fb else \
                          ["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p"]
                    ffmpeg_progress(inputs + [opt, script, "-map", "[v]", "-an", "-frames:v", str(n)] + enc + [out],
                                    chunk_len, cb, "rendering video piece %d" % (idx + 1), cwd=wd)
                    state["opt"], state["fallback"] = opt, fb
                    last = None
                    break
                except ToolError as e:
                    last = e
                    if "nrecognized option" not in str(e) and "Error splitting the argument list" not in str(e) \
                            and not fb and "libx264" not in str(e) and "Unknown encoder" not in str(e):
                        raise
            if last is None:
                break
        if last is not None:
            raise last
        chunks.append(out)
        frames_done = f1
        base += chunk_len
        os.remove(script)
    ui.bar("Video", total, total)
    if not chunks:
        raise ToolError("Nothing to render.")
    lst = os.path.join(wd, "pieces.txt")
    with open(lst, "w", encoding="utf-8") as f:
        for c in chunks:
            f.write("file '%s'\n" % c.replace("'", "'\\''"))
    print("Joining the pieces and adding the dubbed audio ...")
    from .media import ffmpeg
    ffmpeg(["-f", "concat", "-safe", "0", "-i", lst, "-i", dub_wav, "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-t", "%.6f" % total,
            "-movflags", "+faststart", out_path], "joining video")
    for c in chunks:
        os.remove(c)


# --------------------------------------------------------------------------- the dubbing job
def load_cues_auto(srt_path, dur):
    """Read an SRT without asking questions: fix order/numbering/durations by itself, stop on real errors."""
    cues, issues = load_srt(srt_path)
    issues = issues + validate(cues, dur)
    if any(i.level == "error" for i in issues):
        cues = autofix(cues)
        issues = validate(cues, dur)
    errors = [i for i in issues if i.level == "error"]
    if errors or not cues:
        raise ToolError("The SRT has problems that cannot be fixed automatically:\n" +
                        "\n".join("  %s: %s" % (i.where, i.msg) for i in errors[:6]))
    return cues


def dub_video(video, cues, srt_path, lang, voice, look=None, mirror=True):
    """Everything after the SRT is ready: voices -> fit -> edit timeline -> render. Returns a result dict."""
    fps = video_fps(video)
    if not fps:
        raise ToolError("This file has no video stream.")
    dur = probe_duration(video)
    size = video_size(video)
    stem = os.path.splitext(video)[0]
    out_path = "%s_dubbed_%s.mp4" % (stem, lang)
    engine = EdgeEngine()
    ok, _ = engine.available()
    if not ok:
        raise ToolError("edge-tts is not installed. Run: pip install edge-tts")
    sr = SAMPLE_RATE

    audible, silent, skipped = [], 0, 0
    for pos, c in enumerate(cues, 1):
        t = clean_text(c.text)
        if not t:
            silent += 1
        elif c.start >= dur:
            skipped += 1
        else:
            audible.append((pos, c, t))
    audible.sort(key=lambda x: x[1].start)
    if not audible:
        raise ToolError("There is no speakable text in this SRT.")

    ensure_dirs()
    wname = re.sub(r"[^\w.-]+", "_", "%s__%s__%s" % (os.path.splitext(os.path.basename(srt_path))[0], engine.name, voice))[:80]
    wname += "_" + hashlib.sha1(os.path.abspath(srt_path).encode("utf-8")).hexdigest()[:6]
    wd = os.path.join(WORK_DIR, wname)
    os.makedirs(wd, exist_ok=True)
    man = Manifest(os.path.join(wd, "manifest.json"))

    print("\nGenerating %d speech clips (%s, %s) ..." % (len(audible), engine.name, voice))
    items = [(pos, t) for pos, c, t in audible]
    for attempt in range(3):
        failed = generate_clips(items, engine, voice, wd, man)
        if not failed:
            break
        print("\n%d clip(s) failed, e.g. #%s: %s - trying again" % (len(failed), failed[0][0], failed[0][1]))
    else:
        raise ToolError("%d speech clips could not be made (%s). Progress is saved - run it again to continue."
                        % (len(failed), failed[0][1]))
    missing = [pos for pos, _ in items if not os.path.isfile(os.path.join(wd, "raw", "%04d.raw" % pos))]
    if missing:
        raise ToolError("Missing clips for subtitle positions: %s" % missing[:10])

    print("\nFitting speech and editing the timeline ...")
    plan = []
    for k, (pos, c, t) in enumerate(audible):
        nxt = audible[k + 1][1].start if k + 1 < len(audible) else dur
        avail = max(min(c.end, nxt - GUARD, dur - GUARD) - c.start, 0.25)
        hard = max(nxt - GUARD - c.start, 0.25)
        plan.append({"pos": pos, "cue": c, "text": t, "hash": _hash(engine, voice, t),
                     "raw": os.path.join(wd, "raw", "%04d.raw" % pos), "avail": avail, "hard": hard})
    adjust_clips(plan, wd, sr, VOICE_SPEED, VOICE_SPEED, man, fixed=VOICE_SPEED)

    segments, total = plan_timeline(plan, dur, MAX_SLOW)
    asm = os.path.join(wd, "assembled.wav")
    stats = assemble(sorted((int(round(p["new_start"] * sr)), p["adj"]) for p in plan),
                     int(round(total * sr)), sr, asm)
    n_mute, saved, n_slow, added = timeline_stats(segments)
    print("The edit is ready: %d silent part(s) sped up (saves %.1f s), %d scene(s) slowed (adds %.1f s)."
          % (n_mute, saved, n_slow, added))

    look = lk.sanitize(look)
    captions = None
    if look["caption"]["enabled"]:
        captions = lk.caption_cues(plan, total, lk.caption_limit(lang, look, *size))
    windows = build_windows(total, mirror)
    print("Rendering the video ...")
    render(video, asm, out_path, segments, total, fps, PRESET, CRF, wd, windows, look, captions, size, lang)
    out_dur = probe_duration(out_path)

    slowed = [p for p in plan if p["extra"] > 0]
    print("\n================ RESULT ================")
    print("Original video duration : %.3f s" % dur)
    print("Dubbed video duration   : %.3f s  (silent parts -%.1f s, slowed scenes +%.1f s)" % (out_dur, saved, added))
    print("Subtitles dubbed        : %d (silent/empty: %d, beyond video end: %d)" % (len(plan), silent, skipped))
    print("Voice speed             : %.2fx on all %d clips" % (VOICE_SPEED, len(plan)))
    print("Silent parts sped up    : %d  (up to 5 s: 1.3x, over 5 s: 1.5x)" % n_mute)
    print("Scenes slowed down      : %d (max %.1fx slower)" % (n_slow, MAX_SLOW))
    print("Blur box                : %s" % ("on (power %d%%, corners %d%%)" % (round(look["blur"]["power"] * 100),
                                                                              round(look["blur"]["radius"] * 100))
                                            if look["blur"]["enabled"] else "off"))
    print("Dubbed caption          : %s" % ("on" if look["caption"]["enabled"] else "off"))
    if stats["overlaps"]:
        print("Clips that still overlap: %d (starts closer than 0.2 s)" % stats["overlaps"])
    print("Output file             : %s" % out_path)
    print("========================================")
    shutil.rmtree(wd, ignore_errors=True)      # temporary clips are always removed after success
    print("Temporary files deleted.")
    return {"output": out_path, "duration": out_dur, "original": dur, "dubbed": len(plan)}


# --------------------------------------------------------------------------- terminal flow
def _terminal_look(video, lang, st, t0, sample, size):
    look = lk.sanitize(st.get("look"))
    if ui.yes_no("\nBlur the original captions and add the dubbed caption with the saved look?\n"
                 "(rounded blur box, blur %d%%, corners %d%%)" % (round(look["blur"]["power"] * 100),
                                                                  round(look["blur"]["radius"] * 100)), True):
        return look
    pics = os.path.join(os.path.expanduser("~"), "storage", "shared", "Pictures")
    prev = os.path.join(pics if os.path.isdir(pics) else os.path.dirname(video), "bd_preview.jpg")
    wd = os.path.join(WORK_DIR, "preview")
    while True:
        b, c = look["blur"], look["caption"]
        print("\nAll numbers are percent of the picture (left/top edge = 0).")
        b["enabled"] = ui.yes_no("Blur box on?", b["enabled"])
        if b["enabled"]:
            b["x"] = ui.ask_float("  blur box: distance from LEFT", round(b["x"] * 100), 0, 95) / 100
            b["y"] = ui.ask_float("  blur box: distance from TOP", round(b["y"] * 100), 0, 95) / 100
            b["w"] = ui.ask_float("  blur box: WIDTH", round(b["w"] * 100), 2, 100) / 100
            b["h"] = ui.ask_float("  blur box: HEIGHT", round(b["h"] * 100), 2, 100) / 100
            b["radius"] = ui.ask_float("  corner roundness (0-50)", round(b["radius"] * 100), 0, 50) / 100
            b["power"] = ui.ask_float("  blur power (0-100)", round(b["power"] * 100), 0, 100) / 100
        c["enabled"] = ui.yes_no("Dubbed caption on?", c["enabled"])
        if c["enabled"]:
            c["x"] = ui.ask_float("  caption box: distance from LEFT", round(c["x"] * 100), 0, 95) / 100
            c["y"] = ui.ask_float("  caption box: distance from TOP", round(c["y"] * 100), 0, 95) / 100
            c["w"] = ui.ask_float("  caption box: WIDTH", round(c["w"] * 100), 2, 100) / 100
            c["h"] = ui.ask_float("  caption box: HEIGHT", round(c["h"] * 100), 2, 100) / 100
            c["size"] = ui.ask_float("  caption size (1.5-20, % of the shorter side)", round(c["size"] * 100, 1), 1.5, 20) / 100
        look = lk.sanitize(look)
        print("Making a preview ...")
        lk.render_preview(video, t0, look, lang, lk.split_caption(sample, lk.caption_limit(lang, look, *size))[0],
                          size, prev, wd)
        print("Preview saved: open your Gallery -> Pictures -> %s" % os.path.basename(prev))
        if ui.yes_no("Looks good?", True):
            try:
                os.remove(prev)
            except OSError:
                pass
            return look


def run_video():
    st = load_settings()
    print("\n--- Dub a VIDEO (original sound removed, dubbed video exported) ---")
    video = ui.pick_recent("Step 1/4: select the VIDEO", VIDEO_EXTS)
    if not video:
        return
    fps = video_fps(video)
    if not fps:
        raise ToolError("This file has no video stream.")
    dur = probe_duration(video)
    print("Video: %s\nDuration: %s" % (os.path.basename(video), fmt_ts(dur)[:8]))
    stem = os.path.splitext(video)[0]

    lang = ["en", "my"][ui.choose("Dub language", ["English (en)", "Burmese (my)"], default=0)]
    have = ui.choose("The translated SRT", [
        "I already have the translated SRT",
        "Translate automatically (Whisper + online translator)"])
    if have == 1:
        from . import pipeline
        srt = pipeline.make_translated_srt(video, lang, st)
    else:
        srt = ui.pick_recent("Step 2/4: select the TRANSLATED SRT", {".srt"}, start=os.path.dirname(video))
        if not srt:
            return
    vi = ui.choose("Voice", [v[1] for v in VOICES[lang]], default=0)
    voice = VOICES[lang][vi][0]
    orig_srt = stem + ".srt" if os.path.isfile(stem + ".srt") and \
        os.path.abspath(stem + ".srt") != os.path.abspath(srt) else None
    cues, srt = validate_loop(srt, dur, orig_srt)
    if not cues:
        return
    first = clean_text(cues[0].text) or "Sample caption text"
    look = _terminal_look(video, lang, st, max(cues[0].start + 0.3, 0.3), first, video_size(video))
    mirror = ui.yes_no("\nMirror the video before export?\n(cuts it into random 1.5 - 2 min clips and mirrors "
                       "clips 1, 3, 5, ...)", True)
    dub_video(video, cues, srt, lang, voice, look, mirror)
    st["look"] = look
    st.setdefault("voices", {})["edge:%s" % lang] = voice
    save_settings(st)
