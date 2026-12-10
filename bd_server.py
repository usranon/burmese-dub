#!/usr/bin/env python3
"""Burmese Dub - local app server. Starts the GUI at http://127.0.0.1:8765 (only this phone can reach it).

  python bd_server.py          start the server (open the address in Chrome, or use the Burmese Dub app)
"""
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from dubbing import config, history, look as lk, pipeline, stt, translate, ui  # noqa: E402
from dubbing.config import MEDIA_EXTS, VIDEO_EXTS, WORK_DIR  # noqa: E402
from dubbing.jobs import JobManager  # noqa: E402
from dubbing.media import ToolError, probe_duration, video_fps, video_size  # noqa: E402
from dubbing.video import VOICES  # noqa: E402

HOST, PORT = "127.0.0.1", int(os.environ.get("BD_PORT", "8765"))
WEB = os.path.join(HERE, "web")
VERSION = "1.1.0"
IDLE = int(os.environ.get("BD_IDLE", "0"))        # the Android app starts the server with BD_IDLE=180: it quits when unused
LEFT_GRACE = 45                                   # seconds after the app was closed
STATE = {"last_seen": time.time()}
KINDS = {"video": VIDEO_EXTS, "srt": {".srt"}}


def on_job_finished(job):
    """Save the outcome in the history and learn how fast this phone is (for the finish-time estimate)."""
    kw = {"state": job.state, "seconds": int(time.time() - job.started), "error": job.error or ""}
    if job.result:
        kw["output"] = job.result.get("output", "")
    history.update(job.id, **kw)
    if job.state == "done":
        st = config.load_settings()
        st["stage_rate"] = job.learn()
        config.save_settings(st)


MANAGER = JobManager(on_finish=on_job_finished)


def mask(key):
    return ("\u2022" * 6 + key[-4:]) if key else ""


def state_payload():
    st = config.load_settings()
    keys = st.get("api_keys") or {}
    prov = st.get("translate_provider", "gemini")
    return {
        "app": "Burmese Dub", "version": VERSION, "provider": prov, "model": st.get("translate_model", "auto"),
        "keys": {k: mask(keys.get(k, "")) for k in ("gemini", "openai")},
        "hasKey": {"gemini": bool(keys.get("gemini")), "openai": bool(keys.get("openai")), "mymemory": True},
        "openai": st.get("openai") or {}, "mymemoryEmail": st.get("mymemory_email", ""),
        "presets": [{"id": k, "label": v["label"], "get": v["get"]} for k, v in translate.PRESETS.items()],
        "look": lk.sanitize(st.get("look")), "defaultLook": lk.DEFAULT_LOOK,
        "voices": {l: [v[1] for v in vs] for l, vs in VOICES.items()},
        "whisper": bool(stt.find_whisper()), "busy": MANAGER.running(), "autoQuit": IDLE > 0,
    }


def recent(kind, n=10):
    out = []
    for m, size, path in ui.find_recent(KINDS.get(kind, VIDEO_EXTS), n):
        out.append({"path": path, "name": os.path.basename(path), "folder": os.path.basename(os.path.dirname(path)),
                    "size": size, "when": ui._when(m)})
    return out


def browse(path, kind):
    exts = KINDS.get(kind, VIDEO_EXTS)
    root = ui._storage_root() or os.path.expanduser("~")
    path = os.path.abspath(path or root)
    if not os.path.isdir(path):
        path = root
    dirs, files = [], []
    try:
        for e in sorted(os.scandir(path), key=lambda e: e.name.lower()):
            if e.name.startswith("."):
                continue
            if e.is_dir():
                dirs.append(e.name)
            elif os.path.splitext(e.name)[1].lower() in exts:
                files.append({"name": e.name, "path": e.path, "size": e.stat().st_size})
    except OSError:
        pass
    parent = os.path.dirname(path) if path != "/" else None
    return {"path": path, "parent": parent, "dirs": dirs, "files": files}


def frame_jpeg(video, t, width=720):
    r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", "%.3f" % max(t, 0), "-i", video, "-frames:v", "1",
                        "-vf", "scale='min(%d,iw)':-2" % width, "-q:v", "4", "-f", "image2", "-c:v", "mjpeg", "pipe:1"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    if r.returncode != 0 or not r.stdout:
        raise ToolError("Could not read a picture from the video: %s" % r.stderr.decode("utf-8", "replace")[-200:])
    return r.stdout


def video_info(video):
    if not os.path.isfile(video):
        raise ToolError("Video not found.")
    w, h = video_size(video)
    stem = os.path.splitext(video)[0]
    return {"path": video, "name": os.path.basename(video), "duration": probe_duration(video), "width": w, "height": h,
            "fps": video_fps(video), "hasSrt": os.path.isfile(stem + ".srt")}


def apply_settings(body):
    st = config.load_settings()
    if body.get("provider") in ("gemini", "openai", "mymemory"):
        st["translate_provider"] = body["provider"]
    if "model" in body:
        st["translate_model"] = (body["model"] or "auto").strip() or "auto"
    for k, v in (body.get("api_keys") or {}).items():
        if k in ("gemini", "openai") and isinstance(v, str):
            if v.strip():
                st.setdefault("api_keys", {})[k] = v.strip()
            elif body.get("clear_" + k):
                st.setdefault("api_keys", {})[k] = ""
    if isinstance(body.get("openai"), dict):
        o = dict(st.get("openai") or {})
        for k in ("preset", "base", "model"):
            if k in body["openai"]:
                o[k] = (body["openai"][k] or "").strip() or ("auto" if k == "model" else "")
        st["openai"] = o
    if "mymemory_email" in body:
        st["mymemory_email"] = (body["mymemory_email"] or "").strip()
    if body.get("look"):
        st["look"] = lk.sanitize(body["look"])
    config.save_settings(st)


def run_test(body):
    """Test the saved translator with one tiny real request: does the key work, is a limit reached?"""
    st = config.load_settings()
    if body.get("provider"):
        st["translate_provider"] = body["provider"]
    prov, key, model, extra = pipeline.provider_args(st)
    res = translate.check_provider(prov, key, model, extra, "my")
    res["provider"] = prov
    return res


def do_update(root=HERE):
    """Pull the newest version from GitHub (git pull). Returns {changed, output, version}."""
    if MANAGER.running():
        raise ToolError("A video is being made - update when it is finished.")
    if not os.path.isdir(os.path.join(root, ".git")):
        raise ToolError("This copy was not installed with git, so it cannot update itself. "
                        "Run the install command in Termux again.")
    def git(*a):
        return subprocess.run(["git", "-C", root] + list(a), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL, universal_newlines=True, timeout=120)
    before = git("rev-parse", "HEAD").stdout.strip()
    r = git("pull", "--ff-only")
    if r.returncode != 0:
        raise ToolError("The update failed:\n" + r.stdout[-300:])
    after = git("rev-parse", "HEAD").stdout.strip()
    return {"changed": before != after, "output": r.stdout.strip()[-300:], "version": VERSION}


def restart():
    os.execv(sys.executable, [sys.executable] + sys.argv)


def should_quit(now, last_seen, running, idle):
    return idle > 0 and not running and (now - last_seen) > idle


def leave():
    """The app screen was closed: quit soon (unless a video is being made)."""
    if IDLE > 0:
        STATE["last_seen"] = min(STATE["last_seen"], time.time() - max(IDLE - LEFT_GRACE, 0))


def quit_now():
    if shutil.which("termux-wake-unlock"):
        subprocess.call(["termux-wake-unlock"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os._exit(0)


def watch_idle():
    while True:
        time.sleep(10)
        if should_quit(time.time(), STATE["last_seen"], MANAGER.running(), IDLE):
            quit_now()


def start_job(body):
    video = body.get("video", "")
    if not os.path.isfile(video):
        raise ToolError("Choose a video first.")
    st = config.load_settings()
    prov, key, model, extra = pipeline.provider_args(st)
    if translate.needs_key(prov) and not key:
        raise ToolError("Add your %s key in Settings first (the gear icon)." % pipeline.provider_label(prov))
    stem = os.path.splitext(video)[0]
    lang = body.get("lang", "en")
    have_srt = body.get("reuse_srt", True) and os.path.isfile(stem + ".srt")
    plan = ([] if have_srt else ["Whisper"]) + ["Translate", "TTS", "Fit", "Assemble", "Video"]
    look = lk.sanitize(body.get("look"))
    params = {"video": video, "lang": lang, "voice": body.get("voice", 0), "mirror": body.get("mirror", True),
              "look": look, "reuse_srt": body.get("reuse_srt", True), "source_lang": body.get("source_lang", "auto")}
    try:
        dur = probe_duration(video)
    except ToolError:
        dur = 0.0
    job = MANAGER.start("dub", pipeline.auto_dub, params, plan, dur, {}, st.get("stage_rate") or {})
    history.add({"id": job.id, "name": os.path.basename(video), "video": video, "lang": lang,
                 "voice": params["voice"], "mirror": bool(params["mirror"]), "look": look, "provider": prov,
                 "started": time.time(), "state": "running", "seconds": 0, "output": "", "error": "", "duration": dur})
    return job.snapshot()


class Handler(BaseHTTPRequestHandler):
    server_version = "BurmeseDub/" + VERSION

    def log_message(self, *a):          # keep the console (and job logs) clean
        pass

    def _send(self, code, body, ctype="application/json", extra=None):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _api(self, fn):
        try:
            self._send(200, fn())
        except ToolError as e:
            self._send(400, {"error": str(e)})
        except Exception as e:
            self._send(500, {"error": "%s: %s" % (type(e).__name__, e)})

    def do_GET(self):
        STATE["last_seen"] = time.time()
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        p = u.path
        if p == "/api/ping":
            return self._send(200, {"ok": True, "app": "Burmese Dub", "version": VERSION})
        if p == "/api/state":
            return self._api(state_payload)
        if p == "/api/recent":
            return self._api(lambda: recent(q.get("kind", "video")))
        if p == "/api/browse":
            return self._api(lambda: browse(q.get("path", ""), q.get("kind", "video")))
        if p == "/api/info":
            return self._api(lambda: video_info(q.get("video", "")))
        if p == "/api/job":
            return self._send(200, MANAGER.snapshot())
        if p == "/api/history":
            return self._api(history.all_items)
        if p == "/api/frame":
            try:
                return self._send(200, frame_jpeg(q.get("video", ""), float(q.get("t", "1"))), "image/jpeg")
            except ToolError as e:
                return self._send(400, {"error": str(e)})
        # static files
        rel = "index.html" if p in ("/", "") else p.lstrip("/")
        full = os.path.abspath(os.path.join(WEB, rel))
        if not full.startswith(WEB + os.sep) or not os.path.isfile(full):
            return self._send(404, {"error": "not found"})
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)

    def do_POST(self):
        STATE["last_seen"] = time.time()
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except ValueError:
            return self._send(400, {"error": "bad request"})
        p = self.path.split("?")[0]
        if p == "/api/settings":
            return self._api(lambda: (apply_settings(body), state_payload())[1])
        if p == "/api/start":
            return self._api(lambda: start_job(body))
        if p == "/api/test":
            return self._api(lambda: run_test(body))
        if p == "/api/leave":
            leave()
            return self._send(200, {"ok": True})
        if p == "/api/history/remove":
            return self._api(lambda: (history.remove(body.get("id", "")), history.all_items())[1])
        if p == "/api/update":
            try:
                res = do_update()
            except ToolError as e:
                return self._send(400, {"error": str(e)})
            self._send(200, res)
            if res["changed"]:
                threading.Timer(1.0, restart).start()
            return
        if p == "/api/cancel":
            return self._api(lambda: (MANAGER.cancel(), MANAGER.snapshot())[1])
        if p == "/api/preview":
            try:
                video = body.get("video", "")
                size = video_size(video)
                out = os.path.join(WORK_DIR, "gui_preview.jpg")
                lk.render_preview(video, float(body.get("t", 1)), body.get("look"), body.get("lang", "en"),
                                  body.get("sample") or "This is how the dubbed caption will look.", size, out,
                                  os.path.join(WORK_DIR, "preview"))
                with open(out, "rb") as f:
                    return self._send(200, f.read(), "image/jpeg")
            except ToolError as e:
                return self._send(400, {"error": str(e)})
            except Exception as e:
                return self._send(500, {"error": "%s: %s" % (type(e).__name__, e)})
        self._send(404, {"error": "not found"})


def main():
    config.ensure_dirs()
    try:
        srv = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        print("Burmese Dub is already running (port %d is in use). Open http://%s:%d" % (PORT, HOST, PORT))
        return 0
    history.purge()                       # 7-day clean-up of old history entries and leftover work folders
    if IDLE > 0:
        threading.Thread(target=watch_idle, daemon=True).start()
    print("Burmese Dub is running.\nOpen this address in your browser:  http://%s:%d\n(Press CTRL+C to stop.)" % (HOST, PORT))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
