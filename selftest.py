"""Offline self-test: SRT parsing, speed logic, sample-exact assembly, full pipeline with a fake TTS engine."""
import math
import os
import shutil
import struct
import sys
import tempfile
import subprocess
import threading
import time
import types
import urllib.parse
import wave

from dubbing import sync, video
from dubbing.config import SAMPLE_RATE
from dubbing.media import ffmpeg, probe_duration
from dubbing.srt_tools import autofix, fmt_ts, parse_srt, validate

SR = SAMPLE_RATE
QUICK = False          # python dub.py selftest quick  -> skips the long tests (used by setup.sh)


def sine(path, secs, freq=440, sr=SR):
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * freq * i / sr)))
                               for i in range(int(secs * sr))))


def check(name, cond):
    # print to the real console: a GUI job redirects sys.stdout while it runs and would swallow the line
    print(("PASS  " if cond else "FAIL  ") + name, file=sys.__stdout__, flush=True)
    if not cond:
        check.failed += 1
check.failed = 0


class FakeEngine:
    name = "fake"; max_chars = 30; workers = 2
    def synth(self, text, voice, out):          # duration = 0.08 s per character, 0.2 s lead silence
        secs = 0.08 * len(text)
        n_lead = int(0.2 * SR)
        with wave.open(out, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
            w.writeframes(bytes(2 * n_lead))
            w.writeframes(b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 300 * i / SR)))
                                   for i in range(int(secs * SR))))


def test_numbers_and_translate():
    from dubbing import numwords, translate
    exp = {0: "သုည", 10: "ဆယ်", 11: "ဆယ့်တစ်", 25: "နှစ်ဆယ့်ငါး", 100: "တစ်ရာ", 101: "တစ်ရာ့တစ်",
           1000: "တစ်ထောင်", 1234: "တစ်ထောင့်နှစ်ရာ့သုံးဆယ့်လေး", 10000: "တစ်သောင်း", 100000: "တစ်သိန်း",
           1000000: "တစ်သန်း"}
    check("Burmese number words", all(numwords.my_int(k) == v for k, v in exp.items()))
    check("English number words", numwords.en_int(1989) == "one thousand nine hundred eighty-nine" and
          numwords.digits_to_words("$5,000 and 3.5%", "en") == "$ five thousand and three point five percent")
    check("Burmese digits (၂၅) become words", numwords.digits_to_words("၂၅ နှစ်", "my") == "နှစ်ဆယ့်ငါး နှစ်")
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests"))
    import mock_api
    srv, base = mock_api.serve()
    saved = (translate.GEMINI_BASE, translate.MYMEMORY_URL, translate.CACHE_FILE, translate._sleep)
    tmp = tempfile.mkdtemp()
    translate.GEMINI_BASE, translate.MYMEMORY_URL = base + "/v1beta", base + "/mm"
    translate.CACHE_FILE = os.path.join(tmp, "cache.json"); translate._sleep = lambda s_: None
    try:
        rows = []
        for i in range(1, 61):
            t = "这是第%d句话,价格是%d元。" % (i, i * 10) if i != 7 else "这是一个很长的句子 SHORT 需要完整翻译才行啊,真的。"
            rows.append("%d\n00:00:%02d,000 --> 00:00:%02d,500\n%s\n" % (i, i - 1, i - 1, t))
        src = os.path.join(tmp, "s.srt"); open(src, "w", encoding="utf-8").write("\n".join(rows))

        # ---- Gemini: style rules, fast settings, retries, cache
        mock_api.reset(n429=2, drop_once=True, short_once=True)
        out = os.path.join(tmp, "o.srt")
        st_ = translate.translate_srt(src, out, "my", "gemini", "KEY123", "auto", log=lambda m: None)
        cues, _ = parse_srt(open(out, encoding="utf-8").read())
        check("gemini: 60 lines, order + timestamps kept", len(cues) == 60 and all(abs(c.start - i) < 1e-6 for i, c in enumerate(cues)))
        check("gemini: newest non-lite flash model chosen automatically", st_["model"] == "gemini-3.8-flash")
        check("gemini: per-minute limit waited out, dropped line re-asked, short answer re-asked",
              mock_api.STATE["n429"] == 0 and all(c.text.startswith("MY:") for c in cues) and len(cues[6].text) > 5)
        check("gemini: no digit left anywhere", not any(numwords.has_digits(c.text) for c in cues))
        req = mock_api.STATE["requests"][0]
        sysmsg = req["systemInstruction"]["parts"][0]["text"]
        check("gemini: prompt demands native style, nothing skipped, numbers as words",
              "native Burmese" in sysmsg and "Never skip" in sysmsg and "Write EVERY number as words" in sysmsg)
        check("gemini: asks for LOW thinking (this is what made it slow before)",
              req["generationConfig"].get("thinkingConfig") == {"thinkingLevel": "low"})
        calls = mock_api.STATE["calls"]
        translate.translate_srt(src, os.path.join(tmp, "o2.srt"), "my", "gemini", "KEY123", log=lambda m: None)
        check("gemini: finished lines are cached (resume = 0 new calls)", mock_api.STATE["calls"] == calls)

        # a model that does not know the thinking setting -> retried without it
        os.remove(translate.CACHE_FILE)
        mock_api.reset(reject_thinking=True)
        translate.translate_srt(src, os.path.join(tmp, "o4.srt"), "my", "gemini", "KEY123", "gemini-3.8-flash", log=lambda m: None)
        reqs = mock_api.STATE["requests"]
        check("gemini: unsupported thinking setting is skipped automatically",
              "thinkingConfig" in reqs[0]["generationConfig"] and "thinkingConfig" not in reqs[-1]["generationConfig"])

        # ---- clear reasons: key test with limits, wrong key, no connection
        mock_api.reset()
        r = translate.check_provider("gemini", "KEY123", "auto", None, "my")
        check("test: working key -> ok + sample translation", r["ok"] and r["sample"].startswith("MY:") and "25" not in r["sample"])
        r = translate.check_provider("gemini", "WRONG", "auto", None, "my")
        check("test: wrong key -> says the key is rejected", not r["ok"] and "rejected the API key" in r["message"] and r["limit"] is None)
        mock_api.reset(day_limit=True)
        r = translate.check_provider("gemini", "KEY123", "auto", None, "my")
        check("test: DAILY limit hit is reported as such", not r["ok"] and r["limit"] == "day" and "daily free limit" in r["message"])
        mock_api.reset(n429=99)
        r = translate.check_provider("gemini", "KEY123", "gemini-3.8-flash", None, "my")
        check("test: per-minute limit keeps waiting then says so", not r["ok"] and r["limit"] in ("minute", "unknown"))
        translate.GEMINI_BASE = "http://127.0.0.1:1/v1beta"
        r = translate.check_provider("gemini", "KEY123", "auto", None, "my")
        check("test: no connection -> clear message with the VPN hint (not 'busy')", not r["ok"] and "Cannot reach" in r["message"] and "VPN" in r["message"])
        translate.GEMINI_BASE = base + "/v1beta"
        mock_api.reset(delay=4)
        try:
            translate._http_blocking(base + "/v1beta/models/x:generateContent", {"contents": [{"parts": [{"text": "{}"}]}]},
                                     {"x-goog-api-key": "KEY123"}, 1)
            check("timeout is recognised as a timeout", False)
        except translate.ApiError as e:
            check("timeout is recognised as a timeout (not 'offline')", e.kind == "timeout")
        mock_api.reset()

        # ---- cancel in the middle of a slow request
        mock_api.reset(delay=20)
        os.path.exists(translate.CACHE_FILE) and os.remove(translate.CACHE_FILE)
        flag = {"c": False}
        translate.CANCEL = lambda: flag["c"]
        threading.Timer(0.6, lambda: flag.update(c=True)).start()
        t0 = time.time()
        try:
            translate.translate_srt(src, os.path.join(tmp, "o5.srt"), "my", "gemini", "KEY123", "gemini-3.8-flash", log=lambda m: None)
            check("cancel: a slow request is abandoned", False)
        except KeyboardInterrupt:
            check("cancel: a slow request is abandoned within %.1f s (was: stuck for minutes)" % (time.time() - t0), time.time() - t0 < 3)
        translate.CANCEL = lambda: False
        mock_api.reset()

        # ---- OpenAI-compatible (Groq / OpenRouter ...) and MyMemory: free, no card
        os.path.exists(translate.CACHE_FILE) and os.remove(translate.CACHE_FILE)
        ex = {"preset": "custom", "base": base + "/oai/v1"}
        st_ = translate.translate_srt(src, os.path.join(tmp, "o6.srt"), "en", "openai", "OKEY", "auto", log=lambda m: None, extra=ex)
        oa, _ = parse_srt(open(os.path.join(tmp, "o6.srt"), encoding="utf-8").read())
        check("openai-compatible: translates all lines (chatty answers are parsed)", len(oa) == 60 and oa[0].text.startswith("OA:") and not any(numwords.has_digits(c.text) for c in oa))
        check("openai-compatible: picks a chat model automatically, not 'whisper' (%s)" % st_["model"], st_["model"] == "openai/gpt-oss-120b" or "llama" in st_["model"])
        r = translate.check_provider("openai", "BADKEY", "auto", ex, "my")
        check("openai-compatible: wrong key -> rejected message", not r["ok"] and "rejected" in r["message"])
        r = translate.check_provider("openai", "OKEY", "auto", ex, "my")
        check("openai-compatible: test shows a sample", r["ok"] and r["sample"].startswith("OA:"))
        mock_api.reset()
        st_ = translate.translate_srt(src, os.path.join(tmp, "o7.srt"), "my", "mymemory", "", "auto", log=lambda m: None, extra={"email": "me@example.com"})
        mm, _ = parse_srt(open(os.path.join(tmp, "o7.srt"), encoding="utf-8").read())
        q0 = mock_api.STATE["mm_queries"][0]
        check("mymemory: no key needed, one request per line, email passed, html entities decoded",
              len(mm) == 60 and mock_api.STATE["mm_calls"] >= 60 and q0["de"] == "me@example.com" and q0["langpair"] == "zh-CN|my" and "'" in mm[0].text and "&#39;" not in mm[0].text)
        check("mymemory: digits turned into words too", not any(numwords.has_digits(c.text) for c in mm))
        mock_api.reset(mm_quota=True)
        r = translate.check_provider("mymemory", "", "auto", None, "my")
        check("mymemory: daily limit reported", not r["ok"] and r["limit"] == "day")
        try:
            translate.translate_srt(src, os.path.join(tmp, "x.srt"), "en", "gemini", "")
            check("missing key -> clear error", False)
        except Exception as e:
            check("missing key -> clear error", "API key" in str(e))
    finally:
        translate.GEMINI_BASE, translate.MYMEMORY_URL, translate.CACHE_FILE, translate._sleep = saved
        translate.CANCEL = lambda: False
        srv.shutdown(); shutil.rmtree(tmp, ignore_errors=True)


def test_eta_and_learning():
    from dubbing import jobs
    clock = [1000.0]
    real = jobs.time
    jobs.time = types.SimpleNamespace(time=lambda: clock[0])
    try:
        j = jobs.Job("dub", ["Translate", "TTS", "Fit", "Assemble", "Video"], 60.0)
        check("eta: unknown before anything has run", j.eta() is None)
        clock[0] = 1010; j.report("Translate", 10, 10); j.report("TTS", 0, 10)
        clock[0] = 1040; j.report("TTS", 5, 10)
        e = j.eta()
        check("eta: from this job's own pace (half of TTS took 30 s -> about 94 s left, got %.0f)" % e, abs(e - 94.3) < 1.5)
        snap = j.snapshot()
        check("eta: snapshot gives seconds left and a finish time", snap["eta"] == int(e) and snap["finish_at"] == int(clock[0] + e))
        j2 = jobs.Job("dub", ["Translate", "TTS", "Fit", "Assemble", "Video"], 60.0, rates={"Fit": 0.1, "Assemble": 0.05, "Video": 2.0})
        clock[0] = 1000; j2.started = 1000
        clock[0] = 1010; j2.report("Translate", 10, 10); j2.report("TTS", 0, 10)
        clock[0] = 1040; j2.report("TTS", 5, 10)
        check("eta: uses what earlier videos taught about this phone (30 + 129 s, got %.0f)" % j2.eta(), abs(j2.eta() - 159) < 1.5)
        j3 = jobs.Job("dub", ["TTS", "Video"], 60.0, rates={"TTS": 1.0})
        j3.durations = {"TTS": 30.0, "Video": 120.0}; j3.stage_key = None
        r = j3.learn()
        check("eta: learns seconds-per-video-second (TTS blended 1.0 and 0.5 -> 0.75, Video 2.0)", abs(r["TTS"] - 0.75) < 1e-6 and abs(r["Video"] - 2.0) < 1e-6)
        j4 = jobs.Job("dub", ["TTS", "Video"], 10.0); j4.durations = {"TTS": 30.0}; j4.stage_key = None
        check("eta: short test clips do not spoil what was learned", j4.learn() == {})
    finally:
        jobs.time = real


def test_look():
    from dubbing import look as L
    from dubbing.srt_tools import Cue
    lk = L.sanitize({"blur": {"x": 5, "w": 9, "power": 7, "radius": 0.9}, "caption": {"size": 1}})
    check("look: numbers are clamped to sane ranges", lk["blur"]["x"] <= 0.98 and lk["blur"]["w"] <= 1 - lk["blur"]["x"]
          and lk["blur"]["power"] == 1.0 and lk["blur"]["radius"] == 0.5 and lk["caption"]["size"] == 0.2)
    check("look: defaults = blur on, 15% corners, 80% power, caption on",
          L.DEFAULT_LOOK["blur"]["enabled"] and L.DEFAULT_LOOK["blur"]["radius"] == 0.15 and
          L.DEFAULT_LOOK["blur"]["power"] == 0.8 and L.DEFAULT_LOOK["caption"]["enabled"])
    geo = L.blur_geometry(L.sanitize(None), 721, 1281)
    check("look: geometry is even and inside the picture", all(geo[k] % 2 == 0 for k in "xywh") and
          geo["x"] + geo["w"] <= 721 and geo["y"] + geo["h"] <= 1281)
    tmp = tempfile.mkdtemp()
    try:
        mask = os.path.join(tmp, "m.png"); L.write_mask(mask, 200, 80, 12)
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", mask, "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                             stdout=subprocess.PIPE).stdout
        px = lambda x, y: raw[y * 200 + x]
        check("look: mask is white inside, black in the rounded corners", px(100, 40) == 255 and px(0, 0) == 0 and px(199, 79) == 0
              and px(100, 0) == 255 and px(12, 12) >= 250)
        src = os.path.join(tmp, "v.mp4")
        ffmpeg(["-f", "lavfi", "-i", "testsrc=size=640x360:rate=10:duration=4", "-c:v", "libx264", "-preset", "ultrafast",
                "-pix_fmt", "yuv420p", src])
        wav = os.path.join(tmp, "d.wav"); sine(wav, 4.0)
        seg = [{"a": 0.0, "b": 4.0, "f": 1.0, "hold": 0.0, "kind": "speech"}]
        cap = [Cue(1, 0.0, 4.0, "Hello dubbed caption")]
        def run(look, captions, name):
            out = os.path.join(tmp, name)
            video.render(src, wav, out, seg, 4.0, "10/1", "ultrafast", 20, tmp, [(0, 4.0, False)], look, captions, (640, 360), "en")
            return out
        def frame(path, t=2.0):
            return subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", path, "-frames:v", "1", "-f", "rawvideo",
                                   "-pix_fmt", "gray", "-"], stdout=subprocess.PIPE).stdout
        def mad(a, b, x0, x1, y0, y1):
            return sum(abs(a[y * 640 + x] - b[y * 640 + x]) for y in range(y0, y1) for x in range(x0, x1)) / float((x1 - x0) * (y1 - y0))
        base = frame(src)
        lk_b = {"blur": {"enabled": True}, "caption": {"enabled": False}}
        ob = frame(run(lk_b, None, "b.mp4"))
        geo = L.blur_geometry(L.sanitize(lk_b), 640, 360)
        cx, cy = geo["x"] + geo["w"] // 2, geo["y"] + geo["h"] // 2
        check("blur: the box centre is blurred (diff %.1f)" % mad(base, ob, cx - 20, cx + 20, cy - 4, cy + 4),
              mad(base, ob, cx - 20, cx + 20, cy - 4, cy + 4) > 6)
        check("blur: the rounded corner is NOT blurred (diff %.1f)" % mad(base, ob, geo["x"], geo["x"] + 3, geo["y"], geo["y"] + 3),
              mad(base, ob, geo["x"], geo["x"] + 3, geo["y"], geo["y"] + 3) < 3)
        check("blur: everything outside the box is untouched (diff %.1f)" % mad(base, ob, 100, 540, 20, 200),
              mad(base, ob, 100, 540, 20, 200) < 3)
        lk_c = {"blur": {"enabled": False}, "caption": {"enabled": True, "size": 0.08}}
        oc = frame(run(lk_c, cap, "c.mp4"))
        check("caption: text appears inside the caption box (diff %.1f)" % mad(base, oc, 60, 580, 280, 340),
              mad(base, oc, 60, 580, 280, 340) > 2)
        check("caption: nothing changes outside the box", mad(base, oc, 100, 540, 20, 200) < 3)
        off = frame(run({"blur": {"enabled": False}, "caption": {"enabled": False}}, cap, "n.mp4"))
        check("look off: picture identical to the source", mad(base, off, 0, 640, 0, 360) < 3)
        lk_big = {"blur": {"enabled": False}, "caption": {"enabled": True, "x": 0.1, "y": 0.1, "w": 0.8, "h": 0.2, "size": 0.08}}
        ot = frame(run(lk_big, cap, "t.mp4"))
        check("caption: moving the box to the top moves the text there", mad(base, ot, 60, 580, 36, 108) > 2 and
              mad(base, ot, 60, 580, 280, 340) < 2)
        # mirror + blur: blur follows the original caption, text is not backwards
        lk_m = {"blur": {"enabled": True, "x": 0.0, "y": 0.5, "w": 0.3, "h": 0.2}, "caption": {"enabled": False}}
        out = os.path.join(tmp, "mm.mp4")
        video.render(src, wav, out, seg, 4.0, "10/1", "ultrafast", 20, tmp, [(0, 4.0, True)], lk_m, None, (640, 360), "en")
        fm = frame(out)
        flipped = b"".join(base[r * 640:(r + 1) * 640][::-1] for r in range(360))
        check("mirror + blur: picture is flipped and the blur box (left in the source) lands on the right",
              mad(flipped, fm, 0, 640, 0, 180) < 4 and mad(flipped, fm, 450, 620, 190, 250) > 3)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_server():
    """The GUI's server: same calls the screen makes, with a fake voice engine and the mock translator."""
    import json, threading, time, urllib.request, urllib.error
    from http.server import ThreadingHTTPServer
    from dubbing import config, stt, translate, ui
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests"))
    import bd_server, mock_api
    tmp = tempfile.mkdtemp()
    from dubbing import history
    patches = []
    def patch(obj, name, value):
        patches.append((obj, name, getattr(obj, name))); setattr(obj, name, value)
    srv = msrv = None
    try:
        root = os.path.join(tmp, "shared"); os.makedirs(os.path.join(root, "Movies"))
        vid = os.path.join(root, "Movies", "clip.mp4")
        ffmpeg(["-f", "lavfi", "-i", "testsrc=size=640x360:rate=10:duration=14", "-f", "lavfi", "-i", "sine=frequency=300:duration=14",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", vid])
        patch(config, "CONFIG_FILE", os.path.join(tmp, "config.json")); patch(config, "HISTORY_FILE", os.path.join(tmp, "history.json"))
        patch(config, "WORK_DIR", os.path.join(tmp, "work")); patch(video, "WORK_DIR", os.path.join(tmp, "work"))
        patch(bd_server, "WORK_DIR", os.path.join(tmp, "work")); os.makedirs(os.path.join(tmp, "work"))
        patch(ui, "_storage_root", lambda: root)
        patch(translate, "CACHE_FILE", os.path.join(tmp, "cache.json")); patch(translate, "_sleep", lambda s_: None)
        mock_api.reset()
        msrv, base = mock_api.serve()
        patch(translate, "GEMINI_BASE", base + "/v1beta"); patch(translate, "MYMEMORY_URL", base + "/mm")

        class Fake(FakeEngine):
            def available(self): return True, ""
        patch(video, "EdgeEngine", Fake)
        def fake_whisper(src, lang="auto", out=None, model_key="small"):
            out = out or os.path.splitext(src)[0] + ".srt"
            open(out, "w", encoding="utf-8").write(
                "1\n00:00:01,000 --> 00:00:03,000\n他从来没有想过这一天会到来,他已经等了25年。\n\n"
                "2\n00:00:04,000 --> 00:00:06,000\n这是一句很长很长很长很长的话,需要放慢画面才能说完。\n\n"
                "3\n00:00:08,000 --> 00:00:10,000\n再见。\n")
            return out
        patch(stt, "make_srt", fake_whisper)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), bd_server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base_url = "http://127.0.0.1:%d" % srv.server_address[1]

        def call(path, body=None, raw=False):
            req = urllib.request.Request(base_url + path, None if body is None else json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    data = r.read()
                    return (200, data) if raw else (200, json.loads(data))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())

        check("server: ping", call("/api/ping")[1]["app"] == "Burmese Dub")
        code, page = call("/", raw=True)
        check("server: serves the app page + logo", code == 200 and b"Burmese Dub" in page and call("/logo.png", raw=True)[1][:4] == b"\x89PNG")
        check("server: refuses to read files outside the web folder", call("/../bd_server.py", raw=True)[0] in (400, 404) or
              b"import json" not in call("/../bd_server.py", raw=True)[1])
        st = call("/api/state")[1]
        check("server: defaults are blur on, 15% corners, 80% power", st["look"]["blur"]["enabled"] and st["look"]["blur"]["radius"] == 0.15
              and st["look"]["blur"]["power"] == 0.8 and not st["hasKey"]["gemini"])
        code, err = call("/api/start", {"video": vid, "lang": "en"})
        check("server: starting without an API key gives a clear message", code == 400 and "key" in err["error"].lower())
        st = call("/api/settings", {"provider": "gemini", "api_keys": {"gemini": "KEY123"}})[1]
        check("server: key saved and shown masked only", st["hasKey"]["gemini"] and st["keys"]["gemini"].endswith("Y123") and "KEY12" not in json.dumps(st))
        check("server: config file is private (0600)", oct(os.stat(config.CONFIG_FILE).st_mode & 0o777) == "0o600")
        t = call("/api/test", {})[1]
        check("server: 'Save & test' - the key is tested with a real request and a sample is shown",
              t["ok"] and t["provider"] == "gemini" and t["sample"].startswith("MY:") and "gemini-3.8-flash" in t["model"])
        mock_api.reset(day_limit=True); t = call("/api/test", {})[1]
        check("server: test says when the DAILY limit is hit (key is fine)", not t["ok"] and t["limit"] == "day")
        mock_api.reset()
        call("/api/settings", {"provider": "gemini", "api_keys": {"gemini": "WRONG"}}); t = call("/api/test", {})[1]
        check("server: test says when the key is wrong", not t["ok"] and "rejected the API key" in t["message"])
        call("/api/settings", {"provider": "gemini", "api_keys": {"gemini": "KEY123"}})
        st3 = call("/api/settings", {"provider": "openai", "api_keys": {"openai": "OKEY"},
                                     "openai": {"preset": "custom", "base": base + "/oai/v1", "model": ""}})[1]
        t = call("/api/test", {})[1]
        check("server: free OpenAI-compatible translator (Groq etc.) saved + tested", st3["hasKey"]["openai"] and t["ok"] and t["sample"].startswith("OA:"))
        st3 = call("/api/settings", {"provider": "mymemory", "mymemory_email": "me@example.com"})[1]
        t = call("/api/test", {})[1]
        check("server: MyMemory needs no key and works", st3["hasKey"]["mymemory"] and t["ok"] and t["sample"].startswith("MM:"))
        call("/api/settings", {"provider": "gemini"})
        rec = call("/api/recent?kind=video")[1]
        check("server: 10-most-recent list shows the video", rec and rec[0]["name"] == "clip.mp4")
        br = call("/api/browse?kind=video&path=" + urllib.parse.quote(root))[1]
        check("server: browse lists folders", "Movies" in br["dirs"])
        info = call("/api/info?video=" + urllib.parse.quote(vid))[1]
        check("server: video info", abs(info["duration"] - 14) < 0.3 and info["width"] == 640)
        fr = call("/api/frame?video=%s&t=2" % urllib.parse.quote(vid), raw=True)[1]
        check("server: frame is a JPEG", fr[:2] == b"\xff\xd8")
        pv = call("/api/preview", {"video": vid, "t": 2, "lang": "en", "look": st["look"]}, raw=True)[1]
        check("server: preview with blur + caption is a JPEG", pv[:2] == b"\xff\xd8" and len(pv) > 3000)

        # a full job, exactly as the Start button sends it
        look = dict(st["look"]); look["caption"] = dict(look["caption"], size=0.06)
        mock_api.reset()
        j = call("/api/start", {"video": vid, "lang": "en", "voice": 1, "mirror": True, "look": look, "reuse_srt": True})[1]
        check("server: job started", j["state"] == "running")
        busy = call("/api/start", {"video": vid, "lang": "en"})
        check("server: a second job is refused while one runs", busy[0] == 400 and "already running" in busy[1]["error"])
        pcts, t0 = [], time.time()
        while time.time() - t0 < 180:
            j = call("/api/job")[1]
            pcts.append(j["percent"])
            if j["state"] != "running":
                break
            time.sleep(0.4)
        check("server: job finished (%s) %s" % (j["state"], j.get("error") or ""), j["state"] == "done")
        check("server: progress went up to 100%", max(pcts) <= 100 and j["percent"] == 100.0 and pcts == sorted(pcts))
        out = os.path.join(root, "Movies", "clip_dubbed_en.mp4")
        check("server: dubbed video exists and has audio+video", os.path.isfile(out) and probe_duration(out) > 5)
        tr, _ = parse_srt(open(os.path.join(root, "Movies", "clip_en.srt"), encoding="utf-8").read())
        check("server: translated SRT written, digits turned into words", len(tr) == 3 and "twenty" in tr[0].text and
              not any(c.isdigit() for c in tr[0].text))
        check("server: nothing about mirrored clips in the log", "mirror" not in " ".join(j["log"]).lower() and "flip" not in " ".join(j["log"]).lower())
        check("server: result tells where the video is", j["result"]["output"] == out)
        check("server: snapshot has the estimate fields", "eta" in j and "finish_at" in j and j["cancelling"] is False)
        h = call("/api/history")[1]
        check("server: the finished project is in the history", h and h[0]["state"] == "done" and h[0]["output"] == out and h[0]["name"] == "clip.mp4" and h[0]["seconds"] > 0)

        # cancel while the translator is stuck on a slow answer (this is what froze the app before)
        os.remove(out)
        os.remove(translate.CACHE_FILE)
        mock_api.reset(delay=25)
        j = call("/api/start", {"video": vid, "lang": "en", "voice": 0, "look": look})[1]
        time.sleep(1.2); call("/api/cancel", {})
        t1 = time.time()
        while time.time() - t1 < 30:
            j = call("/api/job")[1]
            if j["state"] != "running":
                break
            time.sleep(0.2)
        check("server: Cancel ends a job stuck on a slow translator (%s in %.1f s)" % (j["state"], time.time() - t1),
              j["state"] == "cancelled" and time.time() - t1 < 4)
        mock_api.reset()
        j = call("/api/start", {"video": vid, "lang": "en", "voice": 0, "look": look})
        check("server: a new project can be started right after a cancel", j[0] == 200 and j[1]["state"] == "running")
        call("/api/cancel", {})
        while call("/api/job")[1]["state"] == "running":
            time.sleep(0.2)
        h = call("/api/history")[1]
        check("server: cancelled projects show in the history as cancelled", any(e["state"] == "cancelled" for e in h))
        check("server: history entries can be removed", len(call("/api/history/remove", {"id": h[0]["id"]})[1]) == len(h) - 1)

        # 7-day auto-delete of history + leftover work folders (finished videos are never touched)
        now = time.time()
        history.add({"id": "old1", "name": "old.mp4", "started": now - 8 * 86400, "state": "done"})
        history.add({"id": "new1", "name": "new.mp4", "started": now - 6 * 86400, "state": "done"})
        wd = os.path.join(tmp, "work"); os.makedirs(os.path.join(wd, "oldproj")); os.makedirs(os.path.join(wd, "newproj"))
        os.utime(os.path.join(wd, "oldproj"), (now - 9 * 86400,) * 2)
        names = [e["id"] for e in history.all_items()]
        check("history: entries older than 7 days vanish, newer stay", "old1" not in names and "new1" in names)
        check("history: old leftover work folders deleted, recent kept, the video untouched",
              not os.path.exists(os.path.join(wd, "oldproj")) and os.path.exists(os.path.join(wd, "newproj")) and os.path.exists(vid))

        # update from GitHub (git pull) + auto-quit when unused
        def git(*a, cwd=None):
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main"] + list(a), cwd=cwd,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        origin, w1, app_dir = [os.path.join(tmp, n) for n in ("origin.git", "w1", "appcopy")]
        git("init", "--bare", origin); git("clone", origin, w1)
        open(os.path.join(w1, "v.txt"), "w").write("1"); git("add", ".", cwd=w1); git("commit", "-m", "1", cwd=w1); git("push", "origin", "HEAD:main", cwd=w1)
        git("clone", origin, app_dir)
        open(os.path.join(w1, "v.txt"), "w").write("2"); git("commit", "-am", "2", cwd=w1); git("push", "origin", "HEAD:main", cwd=w1)
        r1 = bd_server.do_update(app_dir)
        check("update: 'Check for updates' pulls the new version (git pull)", r1["changed"] and open(os.path.join(app_dir, "v.txt")).read() == "2")
        check("update: nothing to do when already newest", not bd_server.do_update(app_dir)["changed"])
        try:
            bd_server.do_update(tmp); check("update: a copy without git explains what to do", False)
        except Exception as e:
            check("update: a copy without git explains what to do", "git" in str(e))
        check("idle: the server quits only when nobody uses it", bd_server.should_quit(1000, 800, False, 180) and not bd_server.should_quit(1000, 900, False, 180)
              and not bd_server.should_quit(1000, 0, True, 180) and not bd_server.should_quit(1000, 0, False, 0))
        patch(bd_server, "IDLE", 180); bd_server.STATE["last_seen"] = time.time(); bd_server.leave()
        left = 180 - (time.time() - bd_server.STATE["last_seen"])
        check("idle: closing the app makes the server quit in about 45 s (%.0f s)" % left, 40 < left < 50)

        # the screen's own JavaScript against this same server (needs Node: skipped on the phone)
        js = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests", "gui_test.js")
        if shutil.which("node") and os.path.isfile(js):
            os.remove(out) if os.path.exists(out) else None
            r = subprocess.run(["node", js, base_url, vid], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=300)
            for line in r.stdout.splitlines():
                if line.startswith(("PASS", "FAIL")):
                    check("gui: " + line[6:], line.startswith("PASS"))
            if r.returncode != 0 and "FAIL" not in r.stdout:
                check("gui: script ran (%s)" % r.stdout[-300:], False)
    finally:
        for x in (srv, msrv):
            if x:
                x.shutdown()
        for obj, name, old in reversed(patches):
            setattr(obj, name, old)
        shutil.rmtree(tmp, ignore_errors=True)


def _gray(path, t, w=160, h=120):
    import subprocess
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", path, "-frames:v", "1", "-vf", "scale=%d:%d" % (w, h),
                        "-f", "rawvideo", "-pix_fmt", "gray", "-"], stdout=subprocess.PIPE)
    return r.stdout


def test_video():
    import random
    tmp = tempfile.mkdtemp()
    try:
        class C: pass
        def cue(t_):
            c = C(); c.start = t_; return c
        # --- silent-part rules
        check("silent part up to 5 s -> 1.3x", video.mute_rate(0.6) == 1.3 and video.mute_rate(4.99) == 1.3 and video.mute_rate(5.0) == 1.3)
        check("silent part over 5 s -> 1.5x", video.mute_rate(5.01) == 1.5 and video.mute_rate(60) == 1.5)
        plan = [{"cue": cue(11.0), "dur_final": 1.0}, {"cue": cue(20.0), "dur_final": 1.0},
                {"cue": cue(23.0), "dur_final": 1.0}, {"cue": cue(25.0), "dur_final": 3.5},
                {"cue": cue(27.0), "dur_final": 1.0}]
        segs, total = video.plan_timeline(plan, 40.0, 2.0)
        mutes = [g for g in segs if g["kind"] == "mute"]
        rates = [round(1 / g["f"], 2) for g in mutes]
        check("silent parts get 1.5 / 1.5 / 1.3 / 1.3 / 1.5 (got %s)" % rates, rates == [1.5, 1.5, 1.3, 1.3, 1.5])
        check("sentences themselves stay at normal speed",
              all(g["f"] == 1.0 for g in segs if g["kind"] == "speech"))
        check("a sentence that does not fit slows the picture", any(g["kind"] == "slow" and g["f"] > 1.5 for g in segs))
        check("segments cover the whole video without gaps",
              abs(sum(g["b"] - g["a"] for g in segs) - 40.0) < 1e-6 and all(
                  abs(segs[i]["b"] - segs[i + 1]["a"]) < 1e-9 for i in range(len(segs) - 1)))
        check("total equals the sum of the new segment durations",
              abs(total - sum((g["b"] - g["a"]) * g["f"] + g["hold"] for g in segs)) < 1e-9)
        def new_time(t_):
            acc = 0.0
            for g in segs:
                if t_ >= g["b"] - 1e-9:
                    acc += (g["b"] - g["a"]) * g["f"] + g["hold"]
                else:
                    return acc + (t_ - g["a"]) * g["f"]
            return acc
        check("every sentence starts at the right place on the new timeline",
              all(abs(p["new_start"] - new_time(p["cue"].start)) < 1e-6 for p in plan))
        check("no sentence runs into the next one", all(
            plan[i]["new_start"] + plan[i]["dur_final"] + video.GUARD <= plan[i + 1]["new_start"] + 1e-6
            for i in range(len(plan) - 1)))
        n_mute, saved, n_slow, added = video.timeline_stats(segs)
        check("stats: 5 silent parts sped up, 1 scene slowed", n_mute == 5 and n_slow == 1 and saved > 0 and added > 0)

        # --- mirror windows
        w = video.build_windows(400.0, True, random.Random(1))
        lens = [b - a for a, b, _ in w]
        check("mirror clips are 90-120 s (last may be shorter): %s" % [round(x) for x in lens],
              all(90 <= x <= 120 for x in lens[:-1]) and lens[-1] <= 150)
        check("clips 1, 3, 5 ... are flipped, 2, 4, 6 ... are not", [f for _, _, f in w] == [i % 2 == 0 for i in range(len(w))])
        check("windows are contiguous and cover the timeline", w[0][0] == 0 and abs(w[-1][1] - 400.0) < 1e-9 and all(
            abs(w[i][1] - w[i + 1][0]) < 1e-9 for i in range(len(w) - 1)))
        check("mirror off: nothing flipped", not any(f for _, _, f in video.build_windows(400.0, False)))
        ok = True
        for a_, b_, _ in video.build_windows(total, True, random.Random(2)) + video.build_windows(total, False):
            cs = video.clip_segments(segs, a_, b_)
            ok &= abs(sum((g["b"] - g["a"]) * g["f"] + g["hold"] for g in cs) - (b_ - a_)) < 1e-6
        check("clipping segments to a window keeps its exact length", ok)

        # --- render with a real video
        vid = os.path.join(tmp, "in.mp4")
        ffmpeg(["-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=40",
                "-f", "lavfi", "-i", "sine=frequency=200:duration=40",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", vid])
        wav = os.path.join(tmp, "dub.wav"); sine(wav, total)
        out = os.path.join(tmp, "out.mp4")
        video.render(vid, wav, out, segs, total, "10/1", "ultrafast", 30, tmp, video.build_windows(total, False))
        check("render: duration == planned total (%.2f vs %.2f)" % (probe_duration(out), total),
              abs(probe_duration(out) - total) < 0.2)
        out2 = os.path.join(tmp, "out2.mp4")
        video.render(vid, wav, out2, segs, total, "10/1", "ultrafast", 30, tmp, [(0, 20.0, True), (20.0, total, False)])
        check("render with 2 clips (1 mirrored): duration ok", abs(probe_duration(out2) - total) < 0.2)

        # stress: many segments
        many = [{"cue": cue(0.5 + 0.6 * i), "dur_final": 0.35 + (0.5 if i % 5 == 0 else 0)} for i in range(60)]
        segm, totm = video.plan_timeline(many, 40.0, 2.0)
        wavm = os.path.join(tmp, "dubm.wav"); sine(wavm, totm)
        outm = os.path.join(tmp, "outm.mp4")
        video.render(vid, wavm, outm, segm, totm, "10/1", "ultrafast", 30, tmp, video.build_windows(totm, False))
        check("stress: %d segments render, duration ok" % len(segm), abs(probe_duration(outm) - totm) < 0.2)

        # --- mirror really flips (long video, no retiming)
        big = os.path.join(tmp, "big.mp4")
        ffmpeg(["-f", "lavfi", "-i", "testsrc=size=160x120:rate=5:duration=300", "-c:v", "libx264", "-preset", "ultrafast",
                "-pix_fmt", "yuv420p", big])
        wins = video.build_windows(300.0, True, random.Random(3))
        wavb = os.path.join(tmp, "dubb.wav"); sine(wavb, 300.0, sr=24000)
        outb = os.path.join(tmp, "outb.mp4")
        video.render(big, wavb, outb, [{"a": 0.0, "b": 300.0, "f": 1.0, "hold": 0.0, "kind": "speech"}], 300.0, "5/1",
                     "ultrafast", 30, tmp, wins)
        check("mirror render: duration 300 s", abs(probe_duration(outb) - 300.0) < 0.5)
        def mad(x, y):
            return sum(abs(p_ - q_) for p_, q_ in zip(x, y)) / float(len(x))
        def hflip(img, w_=160, h_=120):
            return b"".join(img[r * w_:(r + 1) * w_][::-1] for r in range(h_))
        t1 = wins[0][0] + 20.0          # inside clip 1 (flipped)
        t2 = wins[1][0] + 20.0          # inside clip 2 (normal)
        src1, out1 = _gray(big, t1), _gray(outb, t1)
        src2, out2_ = _gray(big, t2), _gray(outb, t2)
        check("clip 1 is mirrored (%.1f vs %.1f)" % (mad(out1, hflip(src1)), mad(out1, src1)),
              mad(out1, hflip(src1)) * 3 < mad(out1, src1))
        check("clip 2 is NOT mirrored (%.1f vs %.1f)" % (mad(out2_, src2), mad(out2_, hflip(src2))),
              mad(out2_, src2) * 3 < mad(out2_, hflip(src2)))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_recent_and_flow():
    import builtins, time
    from dubbing import ui
    tmp = tempfile.mkdtemp()
    old_input, old_root = builtins.input, ui._storage_root
    try:
        root = os.path.join(tmp, "shared")
        for sub in ("Movies", "Download", "DCIM/Camera", "Android/data/x", ".hidden"):
            os.makedirs(os.path.join(root, sub))
        now = time.time()
        for i in range(14):                                   # 14 videos, i=0 oldest
            f = os.path.join(root, "Movies", "v%02d.mp4" % i)
            open(f, "wb").write(b"x" * 1000)
            os.utime(f, (now - 1000 + i * 10,) * 2)
        for name in ("Android/data/x/secret.mp4", ".hidden/h.mp4", "Movies/clip_dubbed_en.mp4"):
            open(os.path.join(root, name), "wb").write(b"x")
        found = ui.find_recent({".mp4"}, 10, root)
        names = [os.path.basename(p) for _, _, p in found]
        check("10 most recent videos, newest first", names == ["v%02d.mp4" % i for i in range(13, 3, -1)])
        check("hides Android/, hidden folders and *_dubbed_* outputs",
              not any(n in ("secret.mp4", "h.mp4", "clip_dubbed_en.mp4") for n in names))
        for i in range(12):
            f = os.path.join(root, "Download", "t%02d.srt" % i)
            open(f, "w").write("x")
            os.utime(f, (now - 500 + i * 5,) * 2)
        srts = ui.find_recent({".srt"}, 10, root)
        check("10 most recent SRT files", len(srts) == 10 and os.path.basename(srts[0][2]) == "t11.srt")

        # ---- full "Dub a video" flow with simulated key presses, fake TTS
        vid = os.path.join(root, "Movies", "show.mp4")
        ffmpeg(["-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=14",
                "-f", "lavfi", "-i", "sine=frequency=300:duration=14", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", vid])
        os.utime(vid, (now + 100, now + 100))
        srt = os.path.join(root, "Download", "show_en.srt")
        open(srt, "w", encoding="utf-8").write(
            "1\n00:00:01,000 --> 00:00:03,000\nHello there my friend.\n\n"
            "2\n00:00:04,000 --> 00:00:06,000\nThis sentence is deliberately much too long for its tiny window.\n\n"
            "3\n00:00:07,000 --> 00:00:09,000\nShort one.\n")
        os.utime(srt, (now + 200, now + 200))
        class Fake(FakeEngine):
            label = "fake"
            def available(self): return True, ""
        answers = iter(["1", "", "", "1", "", "", ""])        # video #1, English, "I have SRT", srt #1, male, saved look (yes), mirror (Enter = yes)
        shown = []
        builtins.input = lambda prompt="": (shown.append(prompt), next(answers))[1]
        ui._storage_root = lambda: root
        video.EdgeEngine = Fake
        video.save_settings = lambda s_: None
        video.run_video()
        out = os.path.join(root, "Movies", "show_dubbed_en.mp4")
        check("menu flow produced <video>_dubbed_en.mp4", os.path.isfile(out) and os.path.getsize(out) > 5000)
        check("dubbed video has a sensible length (%.1f s)" % probe_duration(out), 6 < probe_duration(out) < 30)
        check("asked only for: video, language, have-SRT, srt, voice, look, mirror (7 prompts)", len(shown) == 7)
        check("mirror question is the last one", "Mirror" in shown[-1])
        os.remove(out)
        answers = iter(["1", "", "", "1", "", "", "n"])       # same, but mirror = n
        shown[:] = []
        video.run_video()
        check("mirror = n also produces the video", os.path.isfile(out) and os.path.getsize(out) > 5000)
    finally:
        builtins.input, ui._storage_root = old_input, old_root
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    # 1. parsing (Gemini-style quirks)
    txt = "```srt\n1\n00:00:02.000 --> 00:00:05,000\nHello\nworld\n2\n00:00:06,000 --> 00:00:07,500\nSecond\n\n\n3\n0:0:9,5 --> 0:0:12,0\nThird\n```"
    cues, iss = parse_srt(txt)
    check("parse 3 cues", len(cues) == 3 and not iss)
    check("multi-line text kept", cues[0].text == "Hello\nworld")
    check("short timestamp parsed", abs(cues[2].start - 9.5) < 1e-6)
    check("fmt_ts", fmt_ts(3725.0421) == "01:02:05,042")
    bad, _ = parse_srt("1\n00:00:05,000 --> 00:00:09,000\nA\n\n2\n00:00:01,000 --> 00:00:01,000\nB\n")
    levels = [i.level for i in validate(bad)]
    check("detect non-chronological + bad duration", levels.count("error") == 2)
    check("autofix sorts", [c.index for c in autofix(bad)] == [1, 2] and autofix(bad)[0].start == 1.0)

    # 2. speed decisions
    s, st = sync.decide_speed(5, 4, 6, 1.25, 1.5)
    check("5s into 4s -> 1.25x", abs(s - 1.25) < 1e-9 and st == "fit")
    s, st = sync.decide_speed(3, 4, 6, 1.25, 1.5)
    check("3s into 4s -> natural speed", s == 1.0 and st == "ok")
    s, st = sync.decide_speed(6, 4, 5, 1.25, 1.5)
    check("too long, gap available -> cap, no collision", abs(s - 1.25) < 1e-9 and st == "long")
    s, st = sync.decide_speed(6, 4, 4.2, 1.25, 1.5)
    check("collision -> emergency speed", st == "pushed" and 1.25 < s <= 1.5)
    s, st = sync.decide_speed(9, 4, 4.2, 1.25, 1.5)
    check("hopeless -> overlap flagged, speed capped", st == "overlap" and abs(s - 1.5) < 1e-9)

    # 3. assembly is sample exact, incl. overlap + truncation
    tmp = tempfile.mkdtemp()
    try:
        a, b, c = [os.path.join(tmp, n) for n in ("a.wav", "b.wav", "c.wav")]
        sine(a, 1.0); sine(b, 2.0); sine(c, 3.0)
        total = 10 * SR
        out = os.path.join(tmp, "o.wav")
        stats = sync.assemble([(1 * SR, a), (5 * SR, b), (int(5.5 * SR), c)], total, SR, out)
        with wave.open(out, "rb") as r:
            check("exact frame count", r.getnframes() == total)
            data = r.readframes(total)
        nz = lambda i: struct.unpack_from("<h", data, 2 * i)[0] != 0
        check("silence before first clip", not any(nz(i) for i in range(0, SR - 1, 997)))
        check("clip A starts exactly at 1.000 s", nz(1 * SR + 50) and not nz(1 * SR - 1))
        check("clip B starts exactly at 5.000 s", nz(5 * SR + 50))
        check("overlap counted", stats["overlaps"] == 1)
        check("silence between clips", not any(nz(i) for i in range(int(2.1 * SR), 5 * SR - 1, 997)))

        # 4. full pipeline with a fake TTS engine, using real ffmpeg
        orig = os.path.join(tmp, "orig.wav")
        sine(orig, 12.0, sr=16000)
        man = sync.Manifest(os.path.join(tmp, "m.json"))
        eng = FakeEngine()
        cues = [(1, 1.0, 3.0, "Hello there!"), (2, 4.0, 5.0, "A rather long sentence for this window."),
                (3, 8.0, 10.0, "Short.")]
        items = [(i, t) for i, s_, e_, t in cues]
        failed = sync.generate_clips(items, eng, "v", tmp, man)
        check("TTS clips generated (long text split+joined)", not failed and all(
            os.path.getsize(os.path.join(tmp, "raw", "%04d.raw" % i)) > 0 for i, _ in items))
        failed = sync.generate_clips(items, eng, "v", tmp, man)
        check("resume reuses clips", not failed)
        plan = []
        for k, (i, s_, e_, t) in enumerate(cues):
            nxt = cues[k + 1][1] if k + 1 < len(cues) else 12.0
            class C: pass
            c_ = C(); c_.start, c_.end = s_, e_
            plan.append({"pos": i, "cue": c_, "text": t, "hash": sync._hash(eng, "v", t),
                         "raw": os.path.join(tmp, "raw", "%04d.raw" % i),
                         "avail": max(min(e_, nxt - .02) - s_, .25), "hard": max(nxt - .02 - s_, .25)})
        sync.adjust_clips(plan, tmp, SR, 1.25, 1.5, man)
        check("lead silence trimmed (clip 3 ~0.48 s)", abs(plan[2]["dur_raw"] - 0.48) < 0.05)
        check("clip 2 was sped up", plan[1]["speed"] > 1.0)
        total = int(round(12.0 * SR))
        asm = os.path.join(tmp, "asm.wav")
        sync.assemble(sorted((int(round(p["cue"].start * SR)), p["adj"]) for p in plan), total, SR, asm)
        final = os.path.join(tmp, "final.mp3")
        sync.finalize(asm, final, "mp3", orig, 12.0, 0.0, SR)
        check("MP3 output duration ~12 s", abs(probe_duration(final) - 12.0) < 0.1)
        wavout = os.path.join(tmp, "final.wav")
        sync.finalize(asm, wavout, "wav", orig, 12.0, 0.0, SR)
        check("WAV output duration == 12.000 s", abs(probe_duration(wavout) - 12.0) < 1e-6)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    test_numbers_and_translate()
    test_look()
    test_eta_and_learning()
    if not QUICK:                      # the long ones: video rendering, the GUI server, the terminal flow
        test_server()
        test_video()
        test_recent_and_flow()
    print("\n%s" % ("ALL TESTS PASSED" if not check.failed else "%d TEST(S) FAILED" % check.failed))
    return 1 if check.failed else 0


if __name__ == "__main__":
    sys.exit(main())

