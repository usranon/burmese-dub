#!/usr/bin/env python3
"""Burmese Dub - terminal entry point.

  python dub.py            interactive menu
  python dub.py srt        run operation 1 directly
  python dub.py video      dub a video directly
  python dub.py translate  translate an SRT
  python dub.py settings   translator API key
  python dub.py selftest   offline self-test (no internet needed)
"""
import os
import sys
import traceback

if sys.version_info < (3, 8):
    sys.exit("Python 3.8+ is required (pkg install python).")

from dubbing import config, pipeline, stt, sync, ui, video  # noqa: E402
from dubbing.media import ToolError, need  # noqa: E402

MENU = """
========================================
BURMESE DUB

1. Generate SRT from Video (Whisper)
2. Translate an SRT automatically (Burmese / English)
3. Dub Video (translate + voice + blur + caption + export)
4. Settings (translator API key)
5. Exit
"""


def translate_menu():
    st = config.load_settings()
    src = ui.pick_recent("Select the SRT to translate", {".srt"})
    if not src:
        return
    lang = ["en", "my"][ui.choose("Translate into", ["English (en)", "Burmese (my)"], default=1)]
    pipeline.translate_only(src, lang, st)


def settings_menu():
    from dubbing import translate
    st = config.load_settings()
    ids = ["gemini", "openai", "mymemory"]
    i = ui.choose("Translator (all free, no card needed)", [
        "Gemini API   - free key from aistudio.google.com/apikey, best quality",
        "Groq / OpenRouter / Cerebras - free key from your free account",
        "MyMemory     - no key at all, lowest quality, small daily limit"],
        default=ids.index(st["translate_provider"]) if st.get("translate_provider") in ids else 0)
    prov = ids[i]
    st["translate_provider"] = prov
    if prov == "openai":
        keys = list(translate.PRESETS)
        j = ui.choose("Service", [translate.PRESETS[k]["label"] for k in keys])
        o = dict(st.get("openai") or {})
        o["preset"] = keys[j]
        if keys[j] == "custom":
            o["base"] = ui.ask("Service address (for example https://api.groq.com/openai/v1)", o.get("base", ""))
        elif translate.PRESETS[keys[j]]["get"]:
            print("Free key: %s" % translate.PRESETS[keys[j]]["get"])
        st["openai"] = o
    if prov == "mymemory":
        st["mymemory_email"] = ui.ask("Optional email (raises the daily limit from 5,000 to 50,000 characters)",
                                      st.get("mymemory_email", ""))
    config.save_settings(st)
    if translate.needs_key(prov):
        have = bool((st.get("api_keys") or {}).get(prov))
        if ui.yes_no("A key is %s. Enter a new one?" % ("saved" if have else "missing"), not have):
            st.setdefault("api_keys", {})[prov] = ""
            config.save_settings(st)
            pipeline.get_key(config.load_settings(), prov)
    print("\nTesting the translator with a small real request ...")
    p, key, model, extra = pipeline.provider_args(config.load_settings())
    res = translate.check_provider(p, key, model, extra, "my")
    if res["ok"]:
        print("OK - it works (%s, %.1f s). Sample translation:\n%s" % (res["model"], res["seconds"], res["sample"]))
    else:
        print("NOT working:\n%s" % res["message"])


def guarded(fn):
    try:
        fn()
    except ToolError as e:
        print("\nERROR: %s" % e)
    except KeyboardInterrupt:
        print("\nCancelled.")
    except Exception as e:  # never crash with a raw traceback
        config.ensure_dirs()
        with open(config.ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(traceback.format_exc() + "\n")
        print("\nUnexpected error: %s: %s\nDetails saved to %s" % (type(e).__name__, e, config.ERROR_LOG))


def main(argv):
    config.ensure_dirs()
    if len(argv) > 1 and argv[1] == "selftest":
        import selftest
        selftest.QUICK = "quick" in argv
        return selftest.main()
    try:
        need("ffmpeg")
        need("ffprobe")
    except ToolError as e:
        print("ERROR: %s" % e)
        return 1
    direct = {"srt": stt.run_srt, "video": video.run_video, "translate": translate_menu, "settings": settings_menu}
    if len(argv) > 1 and argv[1] in direct:
        guarded(direct[argv[1]])
        return 0
    while True:
        print(MENU)
        try:
            c = input("Select an option: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if c == "1":
            guarded(stt.run_srt)
        elif c == "2":
            guarded(translate_menu)
        elif c == "3":
            guarded(video.run_video)
        elif c == "4":
            guarded(settings_menu)
        elif c == "5":
            return 0
        else:
            print("Please enter 1, 2, 3, 4 or 5.")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
