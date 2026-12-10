"""Local fake of the translator services (Gemini, an OpenAI-compatible service, MyMemory) for the self-test.
It misbehaves on request: rate limits, daily limit, slow answers, wrong keys, dropped lines."""
import json
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {}


def reset(**kw):
    STATE.clear()
    STATE.update(calls=0, n429=0, day_limit=False, drop_once=False, short_once=False, requests=[], delay=0,
                 reject_thinking=False, good_keys={"KEY123"}, oai_key="OKEY", oai_calls=0, oai_chatty=True,
                 mm_calls=0, mm_quota=False)
    STATE.update(kw)


reset(drop_once=True, short_once=True)


def _quota_error(day):
    qid = "GenerateRequestsPerDayPerProjectPerModel-FreeTier" if day else "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
    return {"error": {"code": 429, "message": "You exceeded your current quota, please check your plan and billing details.",
                      "status": "RESOURCE_EXHAUSTED",
                      "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": qid}]},
                                  {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "1s"}]}}


def _translate_lines(user, prefix="MY:"):
    out = []
    for ln in user.get("lines", []):
        t = ln["text"]
        tr = prefix + t
        if "SHORT" in t and STATE["short_once"]:
            STATE["short_once"] = False
            tr = "x"
        out.append({"id": ln["id"], "text": tr})
    if STATE["drop_once"] and len(out) > 3:
        STATE["drop_once"] = False
        out = out[:-1]
    return out


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        except (BrokenPipeError, ConnectionResetError):      # the client gave up (timeout / cancel): fine
            pass

    def _gemini_key_ok(self):
        if self.headers.get("x-goog-api-key") in STATE["good_keys"]:
            return True
        self._send(400, {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.",
                                   "status": "INVALID_ARGUMENT"}})
        return False

    def _oai_key_ok(self):
        if self.headers.get("Authorization") == "Bearer " + STATE["oai_key"]:
            return True
        self._send(401, {"error": {"message": "Invalid API Key", "type": "invalid_request_error"}})
        return False

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path.startswith("/v1beta/models"):
            if not self._gemini_key_ok():
                return
            ms = [("models/gemini-2.5-flash", ["generateContent"]), ("models/gemini-3.8-flash-lite", ["generateContent"]),
                  ("models/gemini-3.8-flash", ["generateContent"]), ("models/gemini-3.8-flash-image", ["generateContent"]),
                  ("models/gemini-3.5-flash", ["generateContent"]), ("models/text-embedding-004", ["embedContent"])]
            return self._send(200, {"models": [{"name": n, "supportedGenerationMethods": m} for n, m in ms]})
        if u.path == "/oai/v1/models":
            if not self._oai_key_ok():
                return
            return self._send(200, {"data": [{"id": "whisper-large-v3"}, {"id": "llama-3.3-70b-versatile"},
                                             {"id": "openai/gpt-oss-120b"}, {"id": "meta/some-model:free"}]})
        if u.path == "/mm":
            q = urllib.parse.parse_qs(u.query)
            STATE["mm_calls"] += 1
            STATE.setdefault("mm_queries", []).append({k: v[0] for k, v in q.items()})
            if STATE["mm_quota"]:
                return self._send(200, {"responseData": {"translatedText": ""}, "quotaFinished": True, "responseStatus": 429})
            return self._send(200, {"responseData": {"translatedText": "MM:" + q["q"][0] + "&#39;"}, "responseStatus": 200})
        self._send(404, {"error": {"message": "nope"}})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.startswith("/oai/v1/chat/completions"):
            if not self._oai_key_ok():
                return
            STATE["oai_calls"] += 1
            STATE.setdefault("oai_requests", []).append(body)
            user = json.loads(body["messages"][1]["content"])
            text = json.dumps(_translate_lines(user, "OA:"), ensure_ascii=False)
            if STATE["oai_chatty"]:
                text = "Sure! Here is the translation:\n" + text + "\nHope that helps."
            return self._send(200, {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]})
        m = re.match(r"/v1beta/models/(.+):generateContent", self.path)
        if not m:
            return self._send(404, {"error": {"message": "nope"}})
        if not self._gemini_key_ok():
            return
        STATE["calls"] += 1
        STATE["requests"].append(body)
        end = time.time() + STATE["delay"]
        while time.time() < end:
            time.sleep(0.1)
        if STATE["day_limit"]:
            return self._send(429, _quota_error(True))
        if STATE["n429"] > 0:
            STATE["n429"] -= 1
            return self._send(429, _quota_error(False))
        if STATE["reject_thinking"] and "thinkingConfig" in body.get("generationConfig", {}):
            return self._send(400, {"error": {"code": 400, "message": "Unknown name \"thinkingConfig\": thinking is not supported by this model",
                                              "status": "INVALID_ARGUMENT"}})
        user = json.loads(body["contents"][0]["parts"][0]["text"])
        text = "```json\n" + json.dumps(_translate_lines(user), ensure_ascii=False) + "\n```"
        self._send(200, {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}]})


def serve():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]
