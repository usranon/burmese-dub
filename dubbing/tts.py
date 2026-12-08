"""TTS engines. All engines synthesize ONE text chunk into ONE file.

edge  : Microsoft Edge online voices via the unofficial 'edge-tts' package (best quality, many languages)
gtts  : Google Translate voice via 'gTTS' (online, single voice, strict unofficial limits)
espeak: eSpeak NG, fully offline, robotic but supports ~100 languages incl. Burmese
"""
import asyncio
import json
import os
import re
import shutil
import subprocess

from .config import VOICE_CACHE, ensure_dirs
from .media import ToolError

_SENT = re.compile(r"(?<=[.!?;。！？；…။])\s*")


def clean_text(t):
    """Remove markup/music symbols; return '' if nothing speakable is left."""
    t = re.sub(r"<[^>]+>", "", t)
    t = re.sub(r"\{\\[^}]*\}", "", t)
    t = t.replace("♪", " ").replace("♫", " ")
    t = re.sub(r"\s+", " ", t).strip()
    return t if re.search(r"\w", t) else ""


def split_text(text, limit):
    """Split long text at sentence / comma / space boundaries. Never drops characters."""
    text = text.strip()
    if len(text) <= limit:
        return [text]
    pieces = []
    for sent in (s for s in _SENT.split(text) if s):
        while len(sent) > limit:
            cut = max(sent.rfind(c, 0, limit) for c in " ,，、")
            cut = cut + 1 if cut >= limit // 2 else limit
            pieces.append(sent[:cut])
            sent = sent[cut:]
        if sent.strip():
            pieces.append(sent)
    chunks, cur = [], ""
    for p in pieces:
        if cur and len(cur) + len(p) + 1 > limit:
            chunks.append(cur.strip())
            cur = p
        else:
            cur = (cur + " " + p) if cur else p
    if cur.strip():
        chunks.append(cur.strip())
    return chunks


class Engine:
    name = "base"
    label = ""
    max_chars = 500
    workers = 2

    def available(self):
        return True, ""

    def voices(self, lang):
        raise NotImplementedError

    def synth(self, text, voice, out_path):
        raise NotImplementedError


class EdgeEngine(Engine):
    name = "edge"
    label = "edge-tts  (online, Microsoft neural voices, best quality)"
    max_chars = 900
    workers = 4

    def available(self):
        try:
            import edge_tts  # noqa: F401
            return True, ""
        except Exception:
            return False, "pip install edge-tts"

    def voices(self, lang):
        data = None
        try:
            import edge_tts
            data = asyncio.run(edge_tts.list_voices())
            ensure_dirs()
            with open(VOICE_CACHE, "w", encoding="utf-8") as f:
                json.dump(data, f)
        except Exception as e:
            if os.path.isfile(VOICE_CACHE):
                with open(VOICE_CACHE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                print("(offline - using the cached voice list)")
            else:
                raise ToolError("Could not fetch the voice list (internet needed the first time): %s" % e)
        base = lang.split("-")[0].lower()
        out = [(v["ShortName"], "%s  [%s]" % (v["ShortName"], v.get("Gender", "?")))
               for v in data if v.get("Locale", "").lower().split("-")[0] == base]
        if not out:
            raise ToolError("edge-tts has no voices for '%s'. Try another engine." % lang)
        return sorted(out)

    def synth(self, text, voice, out_path):
        import edge_tts

        async def go():
            await asyncio.wait_for(edge_tts.Communicate(text, voice).save(out_path), 90)
        asyncio.run(go())


class GttsEngine(Engine):
    name = "gtts"
    label = "gTTS      (online, Google Translate voice, one voice, may rate-limit)"
    max_chars = 400
    workers = 2
    _MAP = {"zh": "zh-CN", "fil": "tl"}

    def available(self):
        try:
            import gtts  # noqa: F401
            return True, ""
        except Exception:
            return False, "pip install gTTS"

    def voices(self, lang):
        code = self._MAP.get(lang, lang)
        return [(code, "Google Translate voice (%s)" % code)]

    def synth(self, text, voice, out_path):
        from gtts import gTTS
        gTTS(text=text, lang=voice).save(out_path)


class EspeakEngine(Engine):
    name = "espeak"
    label = "eSpeak NG (offline, robotic, works for almost any language)"
    max_chars = 2000
    workers = 2
    _MAP = {"zh": "cmn", "fil": "fil"}

    def _bin(self):
        return shutil.which("espeak-ng") or shutil.which("espeak")

    def available(self):
        return (True, "") if self._bin() else (False, "pkg install espeak")

    def voices(self, lang):
        code = self._MAP.get(lang, lang)
        out = []
        try:
            r = subprocess.run([self._bin(), "--voices=" + code], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, universal_newlines=True, errors="replace")
            for line in r.stdout.splitlines()[1:]:
                p = line.split()
                if len(p) >= 4:
                    out.append((p[1], "%s (%s, %s)" % (p[3], p[1], p[2])))
        except Exception:
            pass
        return out or [(code, "default %s voice" % code)]

    def synth(self, text, voice, out_path):
        r = subprocess.run([self._bin(), "-v", voice, "-s", "155", "-w", out_path, "--stdin"],
                           input=text, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, errors="replace")
        if r.returncode != 0:
            raise RuntimeError("espeak failed: %s" % r.stderr.strip()[:200])


def get_engines():
    return [EdgeEngine(), GttsEngine(), EspeakEngine()]
