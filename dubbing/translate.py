"""Automatic subtitle translation. Every provider here is free and needs NO billing or card.

gemini    Gemini API (free key from Google AI Studio). An AI model: follows the style rules (native Burmese /
          English, nothing skipped, every number written as words). Best quality. Default.
openai    Any OpenAI-compatible chat API. Free, no-card services: Groq, OpenRouter (":free" models), Cerebras.
mymemory  No key and no account at all. Plain machine translation, lowest quality, small daily limit.

All of them need internet. The subtitle text is sent to the provider you choose.
"""
import hashlib
import html
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .config import APP_DIR, ensure_dirs
from .media import Cancelled, ToolError
from .numwords import digits_to_words, has_digits
from .srt_tools import Cue, load_srt, write_srt

GEMINI_BASE = os.environ.get("BD_GEMINI_BASE", "https://generativelanguage.googleapis.com/v1beta")
MYMEMORY_URL = os.environ.get("BD_MYMEMORY_URL", "https://api.mymemory.translated.net/get")
STYLE_VERSION = "s3"
CACHE_FILE = os.path.join(APP_DIR, "translate_cache.json")
LANG_NAMES = {"my": "Burmese (Myanmar language, Unicode Burmese script)", "en": "English"}
CANCEL = lambda: False          # the GUI job sets this; polled while waiting for the network

PRESETS = {
    "groq": {"label": "Groq", "base": "https://api.groq.com/openai/v1", "get": "console.groq.com/keys",
             "prefer": ["gpt-oss-120b", "llama-3.3-70b", "qwen", "llama-4", "llama"], "free_only": False},
    "openrouter": {"label": "OpenRouter (free models)", "base": "https://openrouter.ai/api/v1", "get": "openrouter.ai/keys",
                   "prefer": ["gemma-3-27b", "llama-3.3-70b", "qwen", "gpt-oss", "gemma", "llama"], "free_only": True},
    "cerebras": {"label": "Cerebras", "base": "https://api.cerebras.ai/v1", "get": "cloud.cerebras.ai",
                 "prefer": ["gpt-oss", "llama", "qwen"], "free_only": False},
    "custom": {"label": "Other (OpenAI-compatible)", "base": "", "get": "", "prefer": [], "free_only": False},
}
PROVIDER_LABELS = {"gemini": "Gemini API", "openai": "OpenAI-compatible", "mymemory": "MyMemory"}

_COMMON = """You are a professional subtitle translator for video dubbing.
You receive JSON: {"target_language": "...", "context": [...], "lines": [{"id": 1, "text": "..."}]}.
"context" holds earlier lines (source + translation) ONLY for consistency of names and tone - do not translate them.
Translate every item of "lines" into the target language.

ABSOLUTE RULES
1. Translate EVERYTHING: every word, name, number and idea. Never skip, shorten, summarize, merge, add or
   explain anything. If the source line is long, the translation is long.
2. One output item per input item, same "id", same order. Never merge or split lines.
3. Write EVERY number as words - digits, years, dates, times, prices, ages, ordinals, percentages. The output
   must not contain any digit character (0-9 or ၀-၉) at all.
4. Keep the translation speakable: it will be read aloud by a voice actor. No brackets, no notes, no emoji,
   no quotation of the source, no transliteration notes.
5. Reply with ONLY a JSON array: [{"id": <id>, "text": "<translation>"}, ...] - nothing else."""

_BURMESE = """
STYLE FOR BURMESE
- Write as a native Burmese speaker naturally tells a story in spoken narration (colloquial spoken Burmese as used
  in video narration), not stiff literary/written Burmese and not word-for-word machine translation.
- Use correct Unicode Burmese script only. Transliterate foreign names into Burmese script; keep every name
  spelled the same way in every line.
- Numbers as Burmese words, for example 25 -> နှစ်ဆယ့်ငါး, 100 -> တစ်ရာ, 1,234 -> တစ်ထောင့်နှစ်ရာ့သုံးဆယ့်လေး,
  3.5 -> သုံးဒသမငါး, 50% -> ငါးဆယ်ရာခိုင်နှုန်း."""

_ENGLISH = """
STYLE FOR ENGLISH
- Write as a native English speaker naturally tells a story in spoken narration: natural, fluent, idiomatic,
  not word-for-word machine translation. Keep names spelled the same way in every line.
- Numbers as English words, for example 25 -> twenty-five, 1989 -> nineteen eighty-nine, $5 -> five dollars,
  3.5 -> three point five, 50% -> fifty percent."""


def system_prompt(lang):
    return _COMMON + (_BURMESE if lang == "my" else _ENGLISH)


# --------------------------------------------------------------------------- errors
class DailyLimit(ToolError):
    """The provider's daily free limit is used up."""


class ApiError(Exception):
    """kind: offline | timeout | key | region | rate_day | rate_minute | rate | busy | model | other"""

    def __init__(self, kind, status, message, retry=None):
        Exception.__init__(self, message)
        self.kind, self.status, self.message, self.retry = kind, status, message, retry


def _classify(status, text):
    low = text.lower()
    if "api key not valid" in low or "api_key_invalid" in low or "invalid api key" in low or "incorrect api key" in low \
            or "invalid_api_key" in low or status == 401:
        return "key"
    if "location is not supported" in low or "not available in your" in low:
        return "region"
    if status == 429 or "resource_exhausted" in low or "rate limit" in low:
        if "perday" in low or "per day" in low or "daily" in low or "per_day" in low:
            return "rate_day"
        if "perminute" in low or "per minute" in low or "per_minute" in low:
            return "rate_minute"
        return "rate"
    if status == 403 and ("permission" in low or "forbidden" in low):
        return "key"
    if status == 404 or "is not found" in low or "not supported for generatecontent" in low:
        return "model"
    if status >= 500:
        return "busy"
    return "other"


def explain(e, name):
    k, m = e.kind, (e.message or "")[:200]
    if k == "offline":
        return ("Cannot reach %s (%s).\nCheck that the phone has internet. If you use a VPN, turn it off or add "
                "Termux to it (per-app VPN), then try again." % (name, m))
    if k == "timeout":
        return ("%s did not answer in time (%s).\nThe connection is slow or blocked (VPN?). Try again, or switch "
                "between Wi-Fi and mobile data." % (name, m))
    if k == "key":
        return "%s rejected the API key (%s).\nOpen Settings and paste the key again." % (name, m)
    if k == "region":
        return "%s is not available in your country (%s).\nA VPN that also covers Termux may help." % (name, m)
    if k == "rate_day":
        return ("The daily free limit of %s is used up.\nIt resets at midnight Pacific time. Finished lines are saved - "
                "run it again later, or choose another translator in Settings." % name)
    if k == "rate_minute":
        return "The per-minute limit of %s was hit. Wait a minute and try again." % name
    if k == "rate":
        return ("%s says the free limit is reached (it does not say whether per minute or per day).\n"
                "Wait a few minutes; if it keeps happening the daily limit is used up. Finished lines are saved." % name)
    if k == "busy":
        return "%s is overloaded right now (%s). Try again in a few minutes." % (name, m)
    if k == "model":
        return ("%s: that model is not available for this key (%s).\nLeave the model on 'auto' or pick another one."
                % (name, m))
    return "%s error: %s" % (name, m)


# --------------------------------------------------------------------------- http
def _http_blocking(url, payload, headers, timeout):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    h = {"Content-Type": "application/json; charset=utf-8"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method="POST" if payload is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        msg, retry = body[:300], None
        try:
            err = json.loads(body).get("error", {})
            if isinstance(err, dict):
                msg = err.get("message", msg)
                for d in err.get("details", []) or []:
                    m = re.match(r"^([\d.]+)s$", str(d.get("retryDelay", "")))
                    if m:
                        retry = float(m.group(1))
            elif isinstance(err, str):
                msg = err
        except ValueError:
            pass
        raise ApiError(_classify(e.code, body + " " + msg), e.code, msg, retry)
    except (socket.timeout, TimeoutError):
        raise ApiError("timeout", 0, "no answer within %d s" % timeout)
    except urllib.error.URLError as e:
        if isinstance(e.reason, (socket.timeout, TimeoutError)) or "timed out" in str(e.reason):
            raise ApiError("timeout", 0, "no answer within %d s" % timeout)
        raise ApiError("offline", 0, str(e.reason))
    except OSError as e:
        raise ApiError("offline", 0, str(e))
    except ValueError:
        raise ApiError("other", 0, "the server sent something unreadable")


def _http(url, payload=None, headers=None, timeout=75):
    """HTTP in a helper thread so Cancel is noticed within a fraction of a second."""
    box = {}

    def work():
        try:
            box["ok"] = _http_blocking(url, payload, headers, timeout)
        except BaseException as e:      # noqa: BLE001 - re-raised below in the caller's thread
            box["err"] = e
    t = threading.Thread(target=work, daemon=True)
    t.start()
    while t.is_alive():
        t.join(0.25)
        if CANCEL():
            raise Cancelled()
    if "err" in box:
        raise box["err"]
    return box["ok"]


def _sleep(sec):
    end = time.time() + sec
    while time.time() < end:
        if CANCEL():
            raise Cancelled()
        time.sleep(min(0.25, max(0.0, end - time.time())))


# --------------------------------------------------------------------------- cache
class Cache:
    def __init__(self):
        self.data = {}
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            pass

    @staticmethod
    def key(provider, lang, text):
        return hashlib.sha1(("%s|%s|%s|%s" % (STYLE_VERSION, provider, lang, text)).encode("utf-8")).hexdigest()

    def save(self):
        ensure_dirs()
        tmp = CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False)
        os.replace(tmp, CACHE_FILE)


# --------------------------------------------------------------------------- shared LLM logic
def _parse_answer(text, items):
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    if not text.startswith("["):                      # chatty models: take the first JSON array
        a, b = text.find("["), text.rfind("]")
        if a != -1 and b > a:
            text = text[a:b + 1]
    data = json.loads(text)
    if isinstance(data, dict):
        data = data.get("lines") or data.get("translations") or list(data.values())[0]
    out = {int(it["id"]): str(it["text"]).strip() for it in data}
    want = {i for i, _ in items}
    if set(out) != want:
        raise ValueError("answer does not match the request (%d of %d lines)" % (len(set(out) & want), len(want)))
    return out


class LLM:
    llm = True
    name = "AI"

    def __init__(self, lang, log=print):
        self.lang, self.log = lang, log
        self.sys = system_prompt(lang)

    def complete(self, system, user, temperature):          # -> text
        raise NotImplementedError

    def model_name(self):
        return ""

    def _retrying(self, fn):
        offline = busy = 0
        while True:
            try:
                return fn()
            except ApiError as e:
                k = e.kind
                if k in ("offline", "timeout"):
                    offline += 1
                    if offline >= 3:
                        raise ToolError(explain(e, self.name))
                    wait = 3 * offline
                    self.log("%s - trying again in %d s (%d/3) ..." % (
                        "No answer from %s" % self.name if k == "timeout" else "Cannot reach %s (%s)" % (self.name, e.message),
                        wait, offline))
                    _sleep(wait)
                elif k in ("rate_minute", "rate", "busy"):
                    busy += 1
                    if busy > 6:
                        raise (DailyLimit if k == "rate" else ToolError)(explain(e, self.name))
                    wait = e.retry if e.retry else min(60, 4 * 2 ** busy)
                    self.log("%s is %s - waiting %d s ..." % (
                        self.name, "busy" if k == "busy" else "at its rate limit", wait))
                    _sleep(min(wait + 1, 90))
                elif k == "rate_day":
                    raise DailyLimit(explain(e, self.name))
                else:
                    raise ToolError(explain(e, self.name))

    def translate(self, items, context, temperature=0.3, extra=""):
        """items: [(id, text)] -> {id: translation}. ValueError = unusable answer (the caller splits the batch)."""
        payload = {"target_language": LANG_NAMES[self.lang], "context": context,
                   "lines": [{"id": i, "text": t} for i, t in items]}
        if extra:
            payload["note"] = extra
        user = json.dumps(payload, ensure_ascii=False)
        text = self._retrying(lambda: self.complete(self.sys, user, temperature))
        return _parse_answer(text, items)


# --------------------------------------------------------------------------- gemini
_BAD = ("image", "live", "tts", "audio", "vision", "thinking", "exp", "learnlm", "robotics", "computer",
        "embedding", "aqa", "gemma", "customtools")


def rank_models(names):
    """Newest non-lite 'flash' model first (the list changes often, so it is never hard-coded)."""
    cands = []
    for n in names:
        short = n.split("/")[-1]
        m = re.match(r"^gemini-(\d+(?:\.\d+)?)-flash(-lite)?(?:-(.*))?$", short)
        if not m or any(b in short for b in _BAD):
            continue
        cands.append((-float(m.group(1)), 1 if m.group(2) else 0, 1 if m.group(3) else 0, short))
    return [c[3] for c in sorted(cands)]


def list_models(key):
    names, token = [], ""
    for _ in range(5):
        url = "%s/models?pageSize=200%s" % (GEMINI_BASE, ("&pageToken=" + token) if token else "")
        d = _http(url, headers={"x-goog-api-key": key}, timeout=25)
        for m in d.get("models", []):
            if "generateContent" in m.get("supportedGenerationMethods", []):
                names.append(m["name"])
        token = d.get("nextPageToken", "")
        if not token:
            break
    return names


def thinking_variants(model):
    """Gemini models 'think' before answering, which can take minutes for a batch of subtitles. Translation does
    not need it, so ask for the least thinking. Unsupported settings are skipped automatically (None = default)."""
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", model)
    v = float(m.group(1)) if m else 0
    if v >= 3:
        return [{"thinkingLevel": "low"}, None]
    if v >= 2.5:
        return [{"thinkingBudget": 0}, None]
    return [None]


class Gemini(LLM):
    name = "Gemini"

    def __init__(self, key, model="auto", lang="my", log=print):
        LLM.__init__(self, lang, log)
        self.key = key
        self.models = [model] if model and model != "auto" else []
        self.tv_ok = {}

    def model_name(self):
        return self.models[0] if self.models else "gemini"

    def _pick(self):
        if not self.models:
            self.models = rank_models(list_models(self.key))[:4] or ["gemini-2.5-flash", "gemini-2.0-flash"]
        return self.models[0]

    def complete(self, system, user, temperature):
        while True:
            model = self._pick()
            variants = thinking_variants(model)
            if model in self.tv_ok:
                variants = [self.tv_ok[model]]
            result = None
            for tv in variants:
                gc = {"temperature": temperature, "responseMimeType": "application/json", "maxOutputTokens": 8192}
                if tv:
                    gc["thinkingConfig"] = tv
                body = {"systemInstruction": {"parts": [{"text": system}]},
                        "contents": [{"role": "user", "parts": [{"text": user}]}], "generationConfig": gc,
                        "safetySettings": [{"category": c, "threshold": "BLOCK_NONE"} for c in (
                            "HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH",
                            "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT")]}
                try:
                    result = _http("%s/models/%s:generateContent" % (GEMINI_BASE, model), body,
                                   {"x-goog-api-key": self.key}, timeout=75)
                    self.tv_ok[model] = tv
                    break
                except ApiError as e:
                    if e.kind == "other" and e.status == 400 and "thinking" in e.message.lower() and tv is not None:
                        continue                         # this model does not know that setting: try the next one
                    if e.kind == "model" and len(self.models) > 1:
                        self.log("Model %s is not available for this key, trying %s" % (model, self.models[1]))
                        self.models.pop(0)
                        result = False
                        break
                    raise
            if result is False:
                continue
            if result is None:
                raise ApiError("other", 400, "the model rejected the request")
            cands = result.get("candidates") or []
            if not cands:
                raise ValueError("blocked or empty answer: %s" % json.dumps(result.get("promptFeedback", result))[:200])
            if cands[0].get("finishReason") == "MAX_TOKENS":
                raise ValueError("answer too long")
            return "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []))


# --------------------------------------------------------------------------- openai-compatible (Groq, OpenRouter, ...)
_SKIP = ("whisper", "guard", "embed", "tts", "moderation", "orpheus", "rerank", "image", "vision", "audio", "speech")


class OpenAICompat(LLM):
    def __init__(self, key, model="auto", lang="my", log=print, preset="groq", base=""):
        LLM.__init__(self, lang, log)
        self.key, self.model = key, (model or "auto")
        self.preset = PRESETS.get(preset, PRESETS["custom"])
        self.base = (base or self.preset["base"]).rstrip("/")
        self.name = self.preset["label"] if preset != "custom" else "the translator"
        if not self.base:
            raise ToolError("Enter the service address (for example https://api.groq.com/openai/v1) in Settings.")

    def model_name(self):
        return self.model

    def _headers(self):
        h = {"Authorization": "Bearer " + self.key}
        if "openrouter" in self.base:
            h["X-Title"] = "Burmese Dub"
        return h

    def _pick(self):
        if self.model != "auto":
            return self.model
        d = self._retrying(lambda: _http(self.base + "/models", headers=self._headers(), timeout=25))
        ids = [m.get("id", "") for m in (d.get("data") or d.get("models") or []) if isinstance(m, dict)]
        ids = [i for i in ids if i and not any(s in i.lower() for s in _SKIP)]
        if self.preset["free_only"]:
            ids = [i for i in ids if i.endswith(":free")]
        if not ids:
            raise ToolError("%s lists no usable chat model for this key. Type a model name in Settings." % self.name)
        for pref in self.preset["prefer"]:
            for i in ids:
                if pref in i.lower():
                    self.model = i
                    return i
        self.model = ids[0]
        return self.model

    def complete(self, system, user, temperature):
        model = self._pick()
        body = {"model": model, "temperature": temperature, "max_tokens": 8000,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        d = _http(self.base + "/chat/completions", body, self._headers(), timeout=90)
        ch = (d.get("choices") or [{}])[0]
        if ch.get("finish_reason") == "length":
            raise ValueError("answer too long")
        text = (ch.get("message") or {}).get("content") or ""
        if not text.strip():
            raise ValueError("empty answer")
        return text


# --------------------------------------------------------------------------- mymemory (no key)
class MyMemory:
    llm = False
    batch_size = 1
    name = "MyMemory"

    def __init__(self, lang, email="", log=print):
        self.lang, self.email, self.log = lang, email, log

    def model_name(self):
        return "MyMemory"

    @staticmethod
    def source_code(text):
        if re.search(r"[\u3040-\u30ff]", text):
            return "ja"
        if re.search(r"[\uac00-\ud7af]", text):
            return "ko"
        if re.search(r"[\u3400-\u9fff]", text):
            return "zh-CN"
        return "en"

    def _one(self, text):
        params = {"q": text, "langpair": "%s|%s" % (self.source_code(text), self.lang)}
        if self.email:
            params["de"] = self.email
        offline = 0
        while True:
            try:
                d = _http(MYMEMORY_URL + "?" + urllib.parse.urlencode(params), timeout=30)
                break
            except ApiError as e:
                if e.kind in ("offline", "timeout", "busy", "rate_minute"):
                    offline += 1
                    if offline >= 3:
                        raise ToolError(explain(e, self.name))
                    _sleep(3 * offline)
                    continue
                raise (DailyLimit if e.kind in ("rate", "rate_day") else ToolError)(explain(e, self.name))
        status = int(d.get("responseStatus") or 200)
        if status == 429 or d.get("quotaFinished"):
            raise DailyLimit("The daily limit of MyMemory is used up (about 5,000 characters a day; adding an email in "
                             "Settings raises it to 50,000). Finished lines are saved.")
        if status != 200:
            raise ToolError("MyMemory: %s" % (d.get("responseDetails") or status))
        out = html.unescape((d.get("responseData") or {}).get("translatedText") or "").strip()
        if not out:
            raise ToolError("MyMemory returned an empty translation.")
        return out

    def translate(self, items, context=None, temperature=0.0, extra=""):
        res = {}
        for i, t in items:
            pieces = [t] if len(t.encode("utf-8")) <= 450 else re.split(r"(?<=[。！？.!?])\s*", t)
            res[i] = " ".join(self._one(p) for p in pieces if p.strip())
            _sleep(0.15)
        return res


# --------------------------------------------------------------------------- factory + test
def make_provider(provider, key, model, lang, log=print, extra=None):
    extra = extra or {}
    if provider == "gemini":
        return Gemini(key, model, lang, log)
    if provider == "openai":
        return OpenAICompat(key, model, lang, log, extra.get("preset", "groq"), extra.get("base", ""))
    if provider == "mymemory":
        return MyMemory(lang, extra.get("email", ""), log)
    raise ToolError("Unknown translator: %s" % provider)


def needs_key(provider):
    return provider != "mymemory"


def check_provider(provider, key, model="auto", extra=None, lang="my"):
    """One tiny REAL request (a two-line sample). Never raises for API problems: returns
    {ok, message, limit: None|minute|day|unknown, model, seconds, sample}."""
    t0 = time.time()
    res = {"ok": False, "message": "", "limit": None, "model": "", "seconds": 0, "sample": ""}
    if needs_key(provider) and not key:
        res["message"] = "No key saved yet."
        return res
    msgs = []
    try:
        prov = make_provider(provider, key, model, lang, msgs.append, extra)
        out = prov.translate([(1, "He never imagined this day would come."), (2, "He waited 25 years.")], [])
        res.update(ok=True, model=prov.model_name(), sample="\n".join(_clean(out[i], lang) for i in sorted(out)))
        res["message"] = "Working. Model: %s" % prov.model_name()
    except DailyLimit as e:
        res.update(limit="day", message=str(e))
    except ToolError as e:
        text = str(e)
        res["limit"] = "minute" if "per-minute" in text else ("unknown" if "free limit is reached" in text else None)
        res["message"] = text
    except ValueError as e:
        res["message"] = "The translator answered, but not in a usable form (%s). Try another model." % e
    except Cancelled:
        res["message"] = "Cancelled."
    res["seconds"] = round(time.time() - t0, 1)
    return res


# --------------------------------------------------------------------------- driver
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def looks_short(src, tr):
    """Cheap guard against skipped words: a translation much shorter than its source is suspicious."""
    s = len(src.strip())
    if s < 8:
        return False
    cjk = len(_CJK.findall(src)) > s * 0.5
    return len(tr.strip()) < (1.0 if cjk else 0.5) * s


def _clean(tr, lang):
    tr = re.sub(r"\s+", " ", tr).strip()
    if has_digits(tr):
        tr = digits_to_words(tr, lang)
    return tr


def translate_srt(src_path, dst_path, lang, provider="gemini", key="", model="auto", progress=None, log=print,
                  extra=None):
    """Translate every line of an SRT. Timestamps stay exactly as in the source. Finished lines are cached, so a
    stopped run continues where it stopped. Returns a small stats dict."""
    if lang not in LANG_NAMES:
        raise ToolError("Target language must be 'my' (Burmese) or 'en' (English).")
    if needs_key(provider) and not key:
        raise ToolError("No API key yet. Open Settings and paste your %s key." % PROVIDER_LABELS.get(provider, provider))
    cues, _ = load_srt(src_path)
    if not cues:
        raise ToolError("The SRT has no subtitle lines.")
    texts = [" ".join(c.text.split()) for c in cues]
    pid = provider if provider != "openai" else "openai:" + (extra or {}).get("preset", "")
    cache = Cache()
    result, todo = {}, []
    for i, t in enumerate(texts):
        if not t:
            result[i] = ""
            continue
        k = Cache.key(pid, lang, t)
        if k in cache.data:
            result[i] = cache.data[k]
        else:
            todo.append(i)
    cached, total = len(result), len(texts)
    if progress:
        progress(cached, total)
    prov = make_provider(provider, key, model, lang, log, extra)
    if todo:
        log("Translating %d lines (%d already done) with %s ..." % (len(todo), cached, prov.name))
    batch_size = getattr(prov, "batch_size", None) or (20 if lang == "my" else 30)

    def context_for(i):
        return [{"source": texts[j], "translation": result[j]} for j in range(max(0, i - 3), i)
                if j in result and result[j] and texts[j]]

    def run(ids):
        items = [(i, texts[i]) for i in ids]
        try:
            out = prov.translate(items, context_for(ids[0]))
        except ValueError as e:
            if len(ids) > 1:
                h = len(ids) // 2
                run(ids[:h])
                run(ids[h:])
                return
            out = None
            for attempt in range(3):                       # one line: try again, a bit more creative each time
                try:
                    out = prov.translate(items, context_for(ids[0]), 0.3 + 0.3 * attempt, "Translate this line completely.")
                    break
                except ValueError:
                    out = None
            if out is None:
                raise ToolError("Could not get a valid translation for line %d: %s" % (cues[ids[0]].index, e))
        for i, tr in out.items():
            result[i] = _clean(tr, lang)
        for i in ids:                                       # skipped-words guard (AI translators only)
            if prov.llm and looks_short(texts[i], result[i]):
                try:
                    again = prov.translate([(i, texts[i])], context_for(i), 0.2,
                                           "Your previous answer was too short. Translate EVERY word of this line.")
                    cand = _clean(again[i], lang)
                    if len(cand) > len(result[i]):
                        result[i] = cand
                except ValueError:
                    pass
        for i in ids:
            cache.data[Cache.key(pid, lang, texts[i])] = result[i]
        cache.save()
        if progress:
            progress(len(result), total)

    for s in range(0, len(todo), batch_size):
        run(todo[s:s + batch_size])
    if progress:
        progress(total, total)
    missing = [cues[i].index for i, t in enumerate(texts) if t and not result.get(i)]
    if missing:
        raise ToolError("Some lines came back empty: %s" % missing[:10])
    digits = sum(1 for i in result if has_digits(result[i]))
    write_srt([Cue(c.index, c.start, c.end, result.get(i, "")) for i, c in enumerate(cues)], dst_path)
    return {"lines": total, "cached": cached, "digits_left": digits, "model": prov.model_name() or provider,
            "provider": provider}
