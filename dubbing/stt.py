"""Operation 1: speech -> SRT using whisper.cpp (runs natively on Android/Termux)."""
import os
import re
import shutil
import subprocess

from . import ui
from .config import (HOME, MEDIA_EXTS, VIDEO_EXTS, MODEL_DIR, MODEL_URL, MODELS, TMP_DIR, ensure_dirs,
                     load_settings, save_settings)
from .media import ToolError, extract_audio_16k, probe_duration, track, untrack
from .srt_tools import Cue, fmt_ts, load_srt, write_srt

GEMINI_PROMPT = (
    "Translate this SRT file into {LANGUAGE}. Translate ONLY the dialogue text. Keep every subtitle "
    "number and every timestamp line exactly as in the original. Keep the same number of entries in "
    "the same order - do not merge, split, add or remove entries and do not add comments. Keep each "
    "translation natural but concise, so it can be spoken in roughly the same time as the original. "
    "Return the complete SRT file only."
)


def find_whisper():
    for name in ("whisper-cli", "whisper-cpp", "whisper"):
        p = shutil.which(name)
        if p:
            return p
    for rel in ("whisper.cpp/build/bin/whisper-cli", "whisper.cpp/build/bin/main", "whisper.cpp/main"):
        p = os.path.join(HOME, rel)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def model_path(key):
    return os.path.join(MODEL_DIR, MODELS[key][0])


def ensure_model(key):
    path = model_path(key)
    if os.path.isfile(path) and os.path.getsize(path) > 10 * 1024 * 1024:
        return path
    name, size, _ = MODELS[key]
    print("\nModel '%s' (%s) is not on this phone yet." % (key, size))
    if not ui.yes_no("Download it now? (needs internet; resumable)"):
        raise ToolError("A Whisper model is required.")
    if not shutil.which("curl"):
        raise ToolError("curl not found. In Termux run: pkg install curl")
    ensure_dirs()
    part = path + ".part"
    rc = subprocess.call(["curl", "-L", "--fail", "-C", "-", "-o", part, MODEL_URL.format(name)])
    if rc != 0 or not os.path.isfile(part) or os.path.getsize(part) < 10 * 1024 * 1024:
        raise ToolError("Model download failed (curl exit %s). Run option 1 again to resume." % rc)
    os.replace(part, path)
    return path


def _clean_cues(cues):
    out = []
    for c in sorted(cues, key=lambda c: (c.start, c.end)):
        t = " ".join(c.text.split()).strip()
        if not t or t.upper() in ("[BLANK_AUDIO]", "[ BLANK_AUDIO ]"):
            continue
        end = c.end if c.end > c.start else c.start + 0.5
        out.append(Cue(len(out) + 1, c.start, end, t))
    return out


def transcribe(src, lang, model_key, threads, prompt=None):
    binp = find_whisper()
    if not binp:
        raise ToolError("whisper.cpp was not found. Run ./setup.sh again (it installs or builds it).")
    model = ensure_model(model_key)
    ensure_dirs()
    wav = os.path.join(TMP_DIR, "stt_input.wav")
    prefix = os.path.join(TMP_DIR, "stt_out")
    for p in (wav, prefix + ".srt"):
        if os.path.exists(p):
            os.remove(p)
    try:
        print("\nExtracting audio with FFmpeg ...")
        extract_audio_16k(src, wav)
        cmd = [binp, "-m", model, "-f", wav, "-l", lang, "-t", str(threads),
               "-osrt", "-of", prefix, "-pp", "-bs", "1", "-bo", "1"]
        if prompt:
            cmd += ["--prompt", prompt]
        print("Running Whisper (%s model, %d threads). This can take a while on a phone." % (model_key, threads))
        proc = track(subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      stdin=subprocess.DEVNULL, universal_newlines=True, errors="replace", bufsize=1))
        tail = []
        detected = None
        try:
            for line in proc.stdout:
                m = re.search(r"progress\s*=\s*(\d+)\s*%", line)
                if m:
                    ui.bar("Whisper", int(m.group(1)), 100, "(language: %s)" % (detected or lang))
                    continue
                m = re.search(r"auto-detected language:\s*(\w+)", line)
                if m:
                    detected = m.group(1)
                tail.append(line.rstrip())
                tail = tail[-25:]
            proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
            raise
        finally:
            untrack(proc)
        if proc.returncode != 0 or not os.path.isfile(prefix + ".srt"):
            raise ToolError("Whisper failed (exit %s). Last output:\n%s" % (proc.returncode, "\n".join(tail[-8:])))
        ui.bar("Whisper", 100, 100)
        if detected:
            print("Detected language: %s" % detected)
        cues, _ = load_srt(prefix + ".srt")
        cues = _clean_cues(cues)
        if not cues:
            raise ToolError("Whisper produced no speech segments. Try a larger model or set the language manually.")
        return cues
    finally:
        for p in (wav, prefix + ".srt"):
            if os.path.exists(p):
                os.remove(p)


def make_srt(src, lang="auto", out=None, model_key="small"):
    """Whisper -> SRT next to the video (no questions). Returns the SRT path."""
    st = load_settings()
    prompt = "以下是普通话的句子。" if lang == "zh" else None
    cues = transcribe(src, lang, model_key, st["threads"], prompt)
    out = out or os.path.splitext(src)[0] + ".srt"
    write_srt(cues, out)
    return out


def _post_menu(path):
    while True:
        i = ui.choose("What now?", [
            "Show the file location again",
            "Open the SRT (termux-open)",
            "Copy it to the Download folder",
            "Copy the SRT text to the clipboard (needs Termux:API)",
            "Show the Gemini translation prompt",
            "Back to main menu"], default=5)
        if i == 0:
            print("\nSaved at: %s" % path)
        elif i == 1:
            if shutil.which("termux-open"):
                subprocess.call(["termux-open", path])
            else:
                print("termux-open is not installed (pkg install termux-tools).")
        elif i == 2:
            dl = os.path.join(HOME, "storage", "downloads")
            if not os.path.isdir(dl):
                dl = "/storage/emulated/0/Download"
            try:
                shutil.copy2(path, dl)
                print("Copied to %s" % dl)
            except OSError as e:
                print("Could not copy: %s" % e)
        elif i == 3:
            if shutil.which("termux-clipboard-set"):
                with open(path, "rb") as f:
                    subprocess.call(["termux-clipboard-set"], stdin=f)
                print("Copied. (Very long files may exceed the clipboard - use the file instead.)")
            else:
                print("Install with: pkg install termux-api  (and the Termux:API app).")
        elif i == 4:
            print("\n--- Paste this to Gemini together with the SRT file ---\n")
            print(GEMINI_PROMPT.format(LANGUAGE="<your language>"))
            print("\nTip: for very long files send ~300 entries at a time and join the replies.")
        else:
            return


def run_srt(src=None):
    st = load_settings()
    print("\n--- Generate SRT from video (Whisper) ---")
    if src is None:
        src = ui.pick_recent("Select the VIDEO to transcribe", VIDEO_EXTS, browse_exts=MEDIA_EXTS)
    if not src:
        return
    dur = probe_duration(src)
    print("File: %s\nDuration: %s" % (os.path.basename(src), fmt_ts(dur)[:8]))

    model_key = "small"
    print("Model: small (fixed)")

    li = ui.choose("Spoken language", [
        "Detect automatically",
        "Chinese (Mandarin)  [zh]",
        "Enter a language code (en, ja, ko, ...)"])
    prompt = None
    if li == 0:
        lang = "auto"
    elif li == 1:
        lang = "zh"
    else:
        lang = ui.ask("Language code", "en").lower()
    if lang in ("zh", "auto"):
        prompt = "以下是普通话的句子。"   # nudges Whisper to write Simplified Chinese; harmless if detection says otherwise
        if lang == "auto":
            prompt = None

    base = os.path.splitext(src)[0]
    out = base + ".srt"
    if os.path.exists(out):
        c = ui.choose("%s already exists." % os.path.basename(out),
                      ["Overwrite", "Save as a new file (_whisper)", "Cancel"], default=1)
        if c == 2:
            return
        if c == 1:
            out = base + "_whisper.srt"

    cues = transcribe(src, lang, model_key, st["threads"], prompt)
    write_srt(cues, out)
    st["model"] = model_key
    save_settings(st)
    print("\nDone: %d subtitle segments." % len(cues))
    print("SRT saved at:\n  %s" % out)
    print("\nNext: translate this SRT with Gemini (keep numbers + timestamps), then use option 2.")
    _post_menu(out)
