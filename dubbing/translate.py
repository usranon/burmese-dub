"""Automatic subtitle translation.

gemini : Gemini API (Google AI Studio key). An LLM, so it follows the style rules (native Burmese / English,
         nothing skipped, every number written as words). Default.
gcloud : Google Cloud Translation API v2 (key). Plain machine translation - it cannot follow style rules, so
         numbers are converted to words afterwards by us. Free tier: first 500,000 characters per month.

Both need internet. SRT text is sent to Google. Keys are kept in ~/.ai_dubbing/config.json (never in the repo).
"""
import hashlib
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from .config import APP_DIR, ensure_dirs
from .media import ToolError
from .numwords import digits_to_words, has_digits
from .srt_tools import Cue, load_srt, write_srt

GEMINI_BASE = os.environ.get("BD_GEMINI_BASE", "https://generativelanguage.googleapis.com/v1beta")
GCLOUD_URL = os.environ.get("BD_GCLOUD_URL", "https://translation.googleapis.com/language/translate/v2")
STYLE_VERSION = "s2"
CACHE_FILE = os.path.join(APP_DIR, "translate_cache.json")
LANG_NAMES = {"my": "Burmese (Myanmar language, Unicode Burmese script)", "en": "English"}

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


# --------------------------------------------------------------------------- http
class ApiError(Exception):
    def __init__(self, status, message, retry=None):
        Exception.__init__(self, "HTTP %s: %s" % (status, message))
        self.status, self.message, self.retry = status, message, retry


def _http(url, payload=None, headers=None, timeout=180):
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
            msg = err.get("message", msg)
            for d in err.get("details", []):
                m = re.match(r"^([\d.]+)s$", str(d.get("retryDelay", "")))
                if m:
                    retry = float(m.group(1))
        except ValueError:
            pass
        raise ApiError(e.code, msg, retry)
    except (urllib.error.URLError, OSError) as e:
        raise ApiError(0, "no connection (%s)" % getattr(e, "reason", e))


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
    names = []
    token = ""
    for _ in range(5):
        url = "%s/models?pageSize=200%s" % (GEMINI_BASE, ("&pageToken=" + token) if token else "")
        d = _http(url, headers={"x-goog-api-key": key})
        for m in d.get("models", []):
            if "generateContent" in m.get("supportedGenerationMethods", []):
                names.append(m["name"])
        token = d.get("nextPageToken", "")
        if not token:
            break
    return names


class Gemini:
    def __init__(self, key, model="auto", lang="my", log=print):
        self.key, self.lang, self.log = key, lang, log
        self.models = [model] if model and model != "auto" else []
        self.sys = system_prompt(lang)

    def _pick(self):
        if not self.models:
            try:
                self.models = rank_models(list_models(self.key))[:4]
            except ApiError as e:
                if e.status in (400, 401, 403):
                    raise ToolError("The Gemini API key was rejected (%s). Check the key in Settings." % e.message)
                raise ToolError("Could not reach the Gemini API: %s" % e)
            if not self.models:
                self.models = ["gemini-2.5-flash", "gemini-2.0-flash"]
        return self.models[0]

    def _generate(self, user_json, temperature):
        body = {
            "systemInstruction": {"parts": [{"text": self.sys}]},
            "contents": [{"role": "user", "parts": [{"text": user_json}]}],
            "generationConfig": {"temperature": temperature, "responseMimeType": "application/json",
                                 "maxOutputTokens": 8192},
            "safetySettings": [{"category": c, "threshold": "BLOCK_NONE"} for c in (
                "HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH", "HARM_CATEGORY_SEXUALLY_EXPLICIT",
                "HARM_CATEGORY_DANGEROUS_CONTENT")],
        }
        waits = 0
        while True:
            model = self._pick()
            url = "%s/models/%s:generateContent" % (GEMINI_BASE, model)
            try:
                d = _http(url, body, {"x-goog-api-key": self.key})
            except ApiError as e:
                if e.status in (401, 403) and "key" in e.message.lower():
                    raise ToolError("The Gemini API key was rejected (%s)." % e.message)
                if e.status in (400, 403, 404) and len(self.models) > 1 and \
                        any(w in e.message.lower() for w in ("not found", "not supported", "no longer", "permission")):
                    self.log("Model %s is not available for this key, trying %s" % (model, self.models[1]))
                    self.models.pop(0)
                    continue
                if e.status in (429, 500, 502, 503, 504, 0):
                    waits += 1
                    if waits > 8:
                        raise ToolError("Gemini keeps refusing (%s). This is usually the free-tier limit - progress is "
                                        "saved, run it again in a few minutes (or tomorrow if the daily limit is "
                                        "used up)." % e.message[:160])
                    wait = e.retry if e.retry else min(60, 3 * 2 ** waits)
                    self.log("Gemini is busy (%s) - waiting %d s ..." % (e.status or "offline", wait))
                    time.sleep(min(wait + 1, 90))
                    continue
                raise ToolError("Gemini error: %s" % e)
            cands = d.get("candidates") or []
            if not cands:
                raise ValueError("blocked or empty answer: %s" % json.dumps(d.get("promptFeedback", d))[:200])
            if cands[0].get("finishReason") == "MAX_TOKENS":
                raise ValueError("answer too long")
            text = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []))
            return text

    def translate(self, items, context, temperature=0.3, extra=""):
        """items: [(id, text)] -> {id: translation}. Raises ValueError for a bad answer."""
        payload = {"target_language": LANG_NAMES[self.lang], "context": context,
                   "lines": [{"id": i, "text": t} for i, t in items]}
        if extra:
            payload["note"] = extra
        text = self._generate(json.dumps(payload, ensure_ascii=False), temperature).strip()
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
        data = json.loads(text)
        if isinstance(data, dict):
            data = data.get("lines") or data.get("translations") or list(data.values())[0]
        out = {}
        for it in data:
            out[int(it["id"])] = str(it["text"]).strip()
        want = {i for i, _ in items}
        if set(out) != want:
            raise ValueError("answer does not match the request (%d of %d lines)" % (len(set(out) & want), len(want)))
        return out


# --------------------------------------------------------------------------- google cloud translation
class GCloud:
    def __init__(self, key, lang, log=print):
        self.key, self.lang, self.log = key, lang, log

    def translate(self, items):
        url = GCLOUD_URL + "?" + urllib.parse.urlencode({"key": self.key})
        waits = 0
        while True:
            try:
                d = _http(url, {"q": [t for _, t in items], "target": self.lang, "format": "text"})
                break
            except ApiError as e:
                if e.status in (400, 401, 403) and e.status != 429:
                    raise ToolError("Google Cloud Translation refused the request: %s" % e.message)
                waits += 1
                if waits > 6:
                    raise ToolError("Google Cloud Translation is not answering: %s" % e)
                time.sleep(min(30, 2 ** waits))
        tr = d["data"]["translations"]
        if len(tr) != len(items):
            raise ToolError("Google Cloud Translation returned %d of %d lines." % (len(tr), len(items)))
        return {i: html.unescape(t["translatedText"]).strip() for (i, _), t in zip(items, tr)}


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


def translate_srt(src_path, dst_path, lang, provider="gemini", key="", model="auto", progress=None, log=print):
    """Translate every line of an SRT. Timestamps and numbering stay exactly as in the source.
    Returns a small stats dict. Finished lines are cached, so a stopped run continues where it stopped."""
    if lang not in LANG_NAMES:
        raise ToolError("Target language must be 'my' (Burmese) or 'en' (English).")
    if not key:
        raise ToolError("No API key yet. Open Settings and paste your %s key." %
                        ("Gemini" if provider == "gemini" else "Google Cloud Translation"))
    cues, issues = load_srt(src_path)
    if not cues:
        raise ToolError("The SRT has no subtitle lines.")
    texts = [" ".join(c.text.split()) for c in cues]
    cache = Cache()
    prov = Cache.key
    result, todo = {}, []
    for i, t in enumerate(texts):
        if not t:
            result[i] = ""
            continue
        k = prov(provider, lang, t)
        if k in cache.data:
            result[i] = cache.data[k]
        else:
            todo.append(i)
    cached = len(result)
    total = len(texts)
    if progress:
        progress(cached, total)
    if todo:
        log("Translating %d lines (%d already done) with %s ..." % (len(todo), cached, provider))
    gem = Gemini(key, model, lang, log) if provider == "gemini" else None
    gc = GCloud(key, lang, log) if provider == "gcloud" else None
    batch_size = 25 if (lang == "my" and gem) else (40 if gem else 100)

    def context_for(i):
        ctx = []
        for j in range(max(0, i - 3), i):
            if j in result and result[j] and texts[j]:
                ctx.append({"source": texts[j], "translation": result[j]})
        return ctx

    def run(ids, depth=0):
        items = [(i, texts[i]) for i in ids]
        try:
            if gem:
                out = gem.translate(items, context_for(ids[0]))
            else:
                out = gc.translate(items)
        except ValueError as e:
            if len(ids) > 1:
                h = len(ids) // 2
                run(ids[:h], depth + 1)
                run(ids[h:], depth + 1)
                return
            for attempt in range(3):                       # one line: try again, a bit more creative each time
                try:
                    out = gem.translate(items, context_for(ids[0]), 0.3 + 0.3 * attempt,
                                        "Translate this line completely.") if gem else None
                    break
                except ValueError:
                    out = None
            if out is None:
                raise ToolError("Could not get a valid translation for line %d: %s" % (cues[ids[0]].index, e))
        for i, tr in out.items():
            result[i] = _clean(tr, lang)
        # skipped-words guard: ask again, one line at a time, for suspiciously short answers
        for i in ids:
            if gem and looks_short(texts[i], result[i]):
                try:
                    again = gem.translate([(i, texts[i])], context_for(i), 0.2,
                                          "Your previous answer was too short. Translate EVERY word of this line.")
                    cand = _clean(again[i], lang)
                    if len(cand) > len(result[i]):
                        result[i] = cand
                except ValueError:
                    pass
        for i in ids:
            cache.data[prov(provider, lang, texts[i])] = result[i]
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
    out_cues = [Cue(c.index, c.start, c.end, result.get(i, "")) for i, c in enumerate(cues)]
    write_srt(out_cues, dst_path)
    return {"lines": total, "cached": cached, "digits_left": digits, "model": (gem.models[0] if gem and gem.models else provider)}
