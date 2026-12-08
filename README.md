<p align="center"><img src="assets/logo.png" width="180" alt="Burmese Dub"></p>

# Burmese Dub

Dub any video into **Burmese or English** on your Android phone. Pick a video, press **Start dubbing**:

1. **Whisper** listens to the video and writes the subtitles (SRT).
2. The SRT is **translated automatically** (Gemini API by default, Google Cloud Translation as an option) in a native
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

## Translator key (one time)

Open **Settings** (gear icon) and paste a key. It is stored only on your phone.

| Translator | Why | Key |
|---|---|---|
| **Gemini API** (recommended) | An AI model: follows the style rules (native Burmese/English, nothing skipped, numbers as words) | free at <https://aistudio.google.com/apikey> |
| Google Cloud Translation | Plain machine translation, free for the first 500,000 characters a month; numbers are turned into words afterwards | Google Cloud project with the Cloud Translation API enabled |

The subtitle text is sent to Google. Free tiers have rate limits: when one is reached the tool waits, and finished
lines are cached, so a stopped job continues where it stopped.

## The Android app

Pushing this repository to GitHub builds it automatically (**Actions > Build APK**). Download **BurmeseDub.apk** from
**Releases > latest**, install it, open it and tap **Allow** when it asks to run commands in Termux
(the installer already switched on `allow-external-apps` for you).

## Folders

`dubbing/` the tool · `web/` the screen · `android/` the app · `tests/` mock servers and screen tests ·
`python dub.py selftest` runs all checks (`selftest quick` is the 3-second version).
