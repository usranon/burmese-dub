import json, re, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {"calls": 0, "n429": 0, "drop_once": True, "short_once": True, "requests": []}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if self.path.startswith("/v1beta/models"):
            ms = [("models/gemini-2.5-flash", ["generateContent"]), ("models/gemini-3.8-flash-lite", ["generateContent"]),
                  ("models/gemini-3.8-flash", ["generateContent"]), ("models/gemini-3.8-flash-image", ["generateContent"]),
                  ("models/gemini-3.5-flash", ["generateContent"]), ("models/text-embedding-004", ["embedContent"])]
            return self._send(200, {"models": [{"name": n, "supportedGenerationMethods": m} for n, m in ms]})
        self._send(404, {"error": {"message": "nope"}})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.startswith("/v2"):
            return self._send(200, {"data": {"translations": [{"translatedText": "G&#39;" + q} for q in body["q"]]}})
        m = re.match(r"/v1beta/models/(.+):generateContent", self.path)
        assert self.headers.get("x-goog-api-key") == "KEY123"
        STATE["calls"] += 1
        STATE["requests"].append(body)
        if STATE["n429"] > 0:
            STATE["n429"] -= 1
            return self._send(429, {"error": {"code": 429, "message": "quota", "details": [{"retryDelay": "1s"}]}})
        user = json.loads(body["contents"][0]["parts"][0]["text"])
        out = []
        for ln in user["lines"]:
            t = ln["text"]
            tr = "MY:" + t
            if "SHORT" in t and STATE["short_once"]:
                STATE["short_once"] = False
                tr = "x"
            out.append({"id": ln["id"], "text": tr})
        if STATE["drop_once"] and len(out) > 3:
            STATE["drop_once"] = False
            out = out[:-1]
        text = "```json\n" + json.dumps(out, ensure_ascii=False) + "\n```"
        self._send(200, {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}]})

def serve():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]
