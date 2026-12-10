"""High-level jobs shared by the terminal menu and the GUI: Whisper -> translate -> dub."""
import getpass
import os

from . import stt, translate, ui
from .config import load_settings, save_settings
from .media import ToolError, probe_duration
from .video import VOICES, dub_video, load_cues_auto


def provider_label(p):
    return translate.PROVIDER_LABELS.get(p, p)


def provider_args(st):
    """(provider, key, model, extra) for translate_srt / check_provider from the saved settings."""
    prov = st.get("translate_provider", "gemini")
    keys = st.get("api_keys") or {}
    if prov == "openai":
        o = st.get("openai") or {}
        return prov, keys.get("openai", ""), o.get("model") or "auto", {"preset": o.get("preset", "groq"), "base": o.get("base", "")}
    if prov == "mymemory":
        return prov, "", "auto", {"email": st.get("mymemory_email", "")}
    return "gemini", keys.get("gemini", ""), st.get("translate_model", "auto"), {}


def get_key(st, provider):
    key = (st.get("api_keys") or {}).get(provider, "")
    if key or ui.NONINTERACTIVE or not translate.needs_key(provider):
        return key
    print("\nNo %s key saved yet." % provider_label(provider))
    if provider == "gemini":
        print("Get a free one at https://aistudio.google.com/apikey  (sign in, Create API key). No card needed.")
    else:
        print("Paste the key of your free account (for example from console.groq.com/keys).")
    key = getpass.getpass("Paste the key here (it will not be shown): ").strip()
    if key:
        st.setdefault("api_keys", {})[provider] = key
        save_settings(st)
    return key


def translate_only(src_srt, lang, st=None, dst=None):
    st = st or load_settings()
    prov, key, model, extra = provider_args(st)
    if translate.needs_key(prov) and not key:
        key = get_key(st, prov)
    dst = dst or "%s_%s.srt" % (os.path.splitext(src_srt)[0].rsplit("_", 1)[0] if src_srt.endswith("_whisper.srt")
                               else os.path.splitext(src_srt)[0], lang)
    info = translate.translate_srt(src_srt, dst, lang, prov, key, model,
                                   progress=lambda d, t: ui.bar("Translate", d, t), log=print, extra=extra)
    print("Translated %d lines with %s%s. Saved: %s" % (
        info["lines"], info["model"], " (%d from the saved cache)" % info["cached"] if info["cached"] else "", dst))
    if info["digits_left"]:
        print("Note: %d line(s) still contain digits." % info["digits_left"])
    return dst


def make_translated_srt(video, lang, st=None, source_lang="auto", reuse=True):
    """<video>.srt (Whisper, original language) -> <video>_<lang>.srt (translated). Returns the translated path."""
    st = st or load_settings()
    stem = os.path.splitext(video)[0]
    src = stem + ".srt"
    if reuse and os.path.isfile(src):
        print("Using the existing SRT: %s" % os.path.basename(src))
    else:
        print("\nListening to the video (Whisper) ...")
        stt.make_srt(video, source_lang, src)
    print("\nTranslating ...")
    return translate_only(src, lang, st, "%s_%s.srt" % (stem, lang))


def auto_dub(p):
    """The GUI 'Start' button: everything from the original video to the finished dubbed video."""
    st = load_settings()
    video, lang = p["video"], p.get("lang", "en")
    if lang not in VOICES:
        raise ToolError("Language must be English or Burmese.")
    if not os.path.isfile(video):
        raise ToolError("Video not found: %s" % video)
    voices = VOICES[lang]
    voice = voices[min(max(int(p.get("voice", 0)), 0), len(voices) - 1)][0]
    srt = p.get("srt")
    if not srt:
        srt = make_translated_srt(video, lang, st, p.get("source_lang", "auto"), p.get("reuse_srt", True))
    cues = load_cues_auto(srt, probe_duration(video))
    look = p.get("look")
    result = dub_video(video, cues, srt, lang, voice, look, bool(p.get("mirror", True)))
    st["look"] = look
    save_settings(st)
    return result
