"""FFmpeg / FFprobe helpers (all through subprocess, nothing loaded into RAM)."""
import json
import os
import shutil
import subprocess
import threading


class ToolError(RuntimeError):
    """A readable error that is shown to the user without a traceback."""


class Cancelled(KeyboardInterrupt):
    """The user pressed Cancel in the app (a KeyboardInterrupt, so every existing 'stopped' handler copes)."""


_ACTIVE = set()
_ACTIVE_LOCK = threading.Lock()


def track(proc):
    """Remember a running child process so Cancel can stop it at once."""
    with _ACTIVE_LOCK:
        _ACTIVE.add(proc)
    return proc


def untrack(proc):
    with _ACTIVE_LOCK:
        _ACTIVE.discard(proc)


def kill_active():
    with _ACTIVE_LOCK:
        procs = list(_ACTIVE)
    for p in procs:
        try:
            p.terminate()
        except OSError:
            pass


def need(tool):
    p = shutil.which(tool)
    if not p:
        raise ToolError("'%s' was not found. In Termux run: pkg install ffmpeg" % tool)
    return p


def run(cmd, what="command", cwd=None):
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           stdin=subprocess.DEVNULL, universal_newlines=True, errors="replace", cwd=cwd)
    except FileNotFoundError:
        raise ToolError("%s: program '%s' not found" % (what, cmd[0]))
    if r.returncode != 0:
        tail = "\n".join(r.stderr.strip().splitlines()[-6:])
        raise ToolError("%s failed (exit %d):\n%s" % (what, r.returncode, tail))
    return r


def ffmpeg(args, what="ffmpeg", cwd=None):
    return run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"] + list(args), what, cwd)


def _probe(path, entries, stream=None):
    cmd = ["ffprobe", "-v", "error"]
    if stream:
        cmd += ["-select_streams", stream]
    cmd += ["-show_entries", entries, "-of", "default=noprint_wrappers=1:nokey=1", path]
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           stdin=subprocess.DEVNULL, universal_newlines=True, errors="replace")
    except FileNotFoundError:
        raise ToolError("'ffprobe' not found. In Termux run: pkg install ffmpeg")
    for tok in r.stdout.split():
        try:
            v = float(tok)
            if v > 0:
                return v
        except ValueError:
            continue
    return None


def probe_duration(path):
    """Duration in seconds, as reported by FFprobe."""
    d = _probe(path, "format=duration") or _probe(path, "stream=duration", "a:0")
    if not d:
        raise ToolError("FFprobe could not read the duration of:\n  %s\n(is it a valid media file?)" % path)
    return d


def extract_audio_16k(src, dst):
    """Any audio/video -> 16 kHz mono PCM WAV (what whisper.cpp needs)."""
    ffmpeg(["-i", src, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", dst],
           "audio extraction")


def atempo_filter(speed):
    """Pitch-preserving tempo filter chain (each atempo only supports 0.5..2.0 safely)."""
    parts = []
    s = float(speed)
    while s > 2.0:
        parts.append("atempo=2.0")
        s /= 2.0
    while s < 0.5:
        parts.append("atempo=0.5")
        s /= 0.5
    parts.append("atempo=%.6f" % s)
    return ",".join(parts)


def concat_to_wav(files, out, sr):
    """Join several audio files (any format) into one mono 16-bit WAV."""
    lst = out + ".txt"
    with open(lst, "w", encoding="utf-8") as f:
        for p in files:
            f.write("file '%s'\n" % p.replace("'", "'\\''"))
    try:
        ffmpeg(["-f", "concat", "-safe", "0", "-i", lst, "-ar", str(sr), "-ac", "1",
                "-c:a", "pcm_s16le", "-f", "wav", out], "joining text chunks")
    finally:
        if os.path.exists(lst):
            os.remove(lst)


def ffmpeg_progress(args, total, on_progress, what="ffmpeg", cwd=None):
    """Run ffmpeg and report encoded seconds (0..total) through on_progress(sec)."""
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-progress", "pipe:1", "-nostats"] + list(args)
    try:
        proc = track(subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      stdin=subprocess.DEVNULL, universal_newlines=True, errors="replace", cwd=cwd))
    except FileNotFoundError:
        raise ToolError("'ffmpeg' not found. In Termux run: pkg install ffmpeg")
    try:
        for line in proc.stdout:
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    on_progress(min(int(line.split("=", 1)[1]) / 1e6, total))
                except ValueError:
                    pass
        err = proc.stderr.read()
        proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        raise
    finally:
        untrack(proc)
    if proc.returncode != 0:
        raise ToolError("%s failed (exit %d):\n%s" % (what, proc.returncode,
                                                    "\n".join(err.strip().splitlines()[-6:])))


def video_fps(path):
    """Average frame rate as an ffmpeg-ready string, or None if there is no video stream."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=avg_frame_rate", "-of", "default=noprint_wrappers=1:nokey=1", path],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                           universal_newlines=True, errors="replace")
    except FileNotFoundError:
        raise ToolError("'ffprobe' not found. In Termux run: pkg install ffmpeg")
    v = r.stdout.strip().split()
    if not v:
        return None
    num, _, den = v[0].partition("/")
    try:
        if float(num) > 0 and float(den or 1) > 0:
            return v[0]
    except ValueError:
        pass
    return "30"


def video_size(path):
    """(width, height) as DISPLAYED (rotation applied); falls back to 1280x720."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height:stream_tags=rotate:stream_side_data=rotation",
                            "-of", "json", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           stdin=subprocess.DEVNULL, universal_newlines=True, errors="replace")
        st = json.loads(r.stdout)["streams"][0]
        w, h = int(st["width"]), int(st["height"])
        rot = st.get("tags", {}).get("rotate")
        for sd in st.get("side_data_list", []) or []:
            if "rotation" in sd:
                rot = sd["rotation"]
        if rot is not None and abs(int(float(rot))) % 180 == 90:
            w, h = h, w
        return w, h
    except Exception:
        return 1280, 720
