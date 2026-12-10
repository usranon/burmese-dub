<p align="center"><img src="assets/logo.png" width="180" alt="Burmese Dub"></p>

# Burmese Dub

Dub any video into **Burmese or English** on your Android phone. Pick a video, press **Start dubbing**:

1. **Whisper** listens to the video and writes the subtitles (SRT).
2. The SRT is **translated automatically** (free translators, Gemini recommended) in a native
   spoken style, without skipping a word, with every number written as words.
3. A natural voice (Male / Female) says every line at **1.25x**.
4. The picture is edited around the voice: **silent parts** are sped up (up to 5 s: 1.3x, over 5 s: 1.5x), a sentence
   that does not fit **slows the picture**, never cutting a word.
5. A **rounded blur box** (default 15% corners, power 80%) hides the original captions; the **dubbed caption** is burned in.
   Position, size and strength are adjustable by dragging on a picture of your video.
6. **Mirror** (on by default): random 1.5 - 2 min clips, clips 1, 3, 5 ... flipped.

Everything runs on the phone inside **Termux**. Only the translator and the voices need internet.

## Install (Termux from F-Droid)

```
curl -fsSL https://raw.githubusercontent.com/usranon/burmese-dub/main/install.sh | bash
```

Takes 10 - 30 minutes the first time (it builds Whisper). Run it again any time to update.

## Use it

**As an app (screen):**

```
cd ~/burmese-dub && python bd_server.py
```

then open `http://127.0.0.1:8765` in Chrome (menu > *Add to Home screen* makes an icon), **or install the Burmese Dub
Android app** (below), which starts the tool and shows the screen for you.

**In the terminal:** `cd ~/burmese-dub && python dub.py` (menu: SRT, translate, dub, settings).

## Translator (one time, all free, no card)

Open **Settings** (gear icon), pick a translator, paste a key if it needs one. **Save & test** checks it with a real
request, shows a sample translation, and tells you if a limit is hit (per minute / per day) or the key is wrong.

| Translator | Why | Key |
|---|---|---|
| **Gemini** (recommended) | An AI model: follows the style rules (native Burmese/English, nothing skipped, numbers as words) | free at <https://aistudio.google.com/apikey> |
| **Groq / OpenRouter / Cerebras** | Other free AI services (OpenAI-compatible); choose one in Settings | free account on the service's site |
| **MyMemory** | No key and no account; lowest quality; about 5,000 characters a day (50,000 with an email) | none |

Keys are stored only on your phone. The subtitle text is sent to the translator you choose. Free tiers have limits:
when one is hit the tool waits or stops with a clear message, and finished lines are cached, so a stopped job
continues where it stopped.

## History, estimate, updates

* The home screen lists your projects under **Start dubbing** (tap one: *Dub again* or *Remove*). Entries and leftover
  work folders are deleted after **7 days**. Finished videos and SRT files are never deleted.
* While a video is made you see a **finish-time estimate** that gets more exact after a few videos.
* **Cancel** stops everything at once and returns to the start screen.
* **Settings > Check for updates** pulls the newest version from GitHub (`git pull`) and restarts the tool.
* The tool inside Termux **stops by itself** about 45 seconds after you close the app (never while a video is being made).

## The Android app

Pushing this repository to GitHub builds it automatically (**Actions > Build APK**). Download **BurmeseDub.apk** from
**Releases > latest**, install it, open it and tap **Allow** when it asks to run commands in Termux
(the installer already switched on `allow-external-apps` for you).

## Folders

`dubbing/` the tool · `web/` the screen · `android/` the app · `tests/` mock servers and screen tests ·
`python dub.py selftest` runs all checks (`selftest quick` is the 3-second version).
