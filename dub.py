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
    st = config.load_settings()
    prov = ["gemini", "gcloud"][ui.choose("Translator", [
        "Gemini API  (recommended: follows the style rules - native Burmese/English, nothing skipped, numbers as words)",
        "Google Cloud Translation  (plain machine translation, free for the first 500,000 characters a month)"],
        default=0 if st["translate_provider"] == "gemini" else 1)]
    st["translate_provider"] = prov
    config.save_settings(st)
    have = bool((st.get("api_keys") or {}).get(prov))
    if ui.yes_no("%s key %s. Enter a new one?" % (pipeline.provider_label(prov), "is saved" if have else "is missing"), not have):
        st.setdefault("api_keys", {})[prov] = ""
        config.save_settings(st)
        pipeline.get_key(config.load_settings(), prov)
    print("Saved.")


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
