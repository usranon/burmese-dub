"""Paths, persistent settings and static tables."""
import json
import os

HOME = os.path.expanduser("~")
APP_DIR = os.environ.get("AI_DUBBING_HOME", os.path.join(HOME, ".ai_dubbing"))
MODEL_DIR = os.path.join(APP_DIR, "models")
WORK_DIR = os.path.join(APP_DIR, "work")
TMP_DIR = os.path.join(APP_DIR, "tmp")
CONFIG_FILE = os.path.join(APP_DIR, "config.json")
VOICE_CACHE = os.path.join(APP_DIR, "edge_voices.json")
ERROR_LOG = os.path.join(APP_DIR, "error.log")
HISTORY_FILE = os.path.join(APP_DIR, "history.json")

# Internal working format for every speech clip and for the assembled track.
SAMPLE_RATE = 24000

MEDIA_EXTS = {
    ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".amr",
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".3gp", ".ts", ".flv",
}

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".3gp", ".ts", ".flv"}

# key -> (file name on huggingface.co/ggerganov/whisper.cpp, size, comment)
MODELS = {
    "tiny": ("ggml-tiny-q5_1.bin", "~31 MB", "fastest, weak accuracy"),
    "base": ("ggml-base-q5_1.bin", "~57 MB", "fast, so-so accuracy"),
    "small": ("ggml-small-q5_1.bin", "~181 MB", "recommended balance for phones"),
    "medium": ("ggml-medium-q5_0.bin", "~515 MB", "best Mandarin accuracy, slow, ~2 GB RAM"),
    "large-v3-turbo": ("ggml-large-v3-turbo-q5_0.bin", "~547 MB", "high accuracy, needs a strong phone"),
}
MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{}"

LANGS = [
    ("en", "English"), ("my", "Burmese"), ("hi", "Hindi"), ("es", "Spanish"),
    ("fr", "French"), ("pt", "Portuguese"), ("id", "Indonesian"), ("ja", "Japanese"),
    ("zh", "Chinese"), ("ko", "Korean"), ("th", "Thai"), ("vi", "Vietnamese"),
    ("ar", "Arabic"), ("ru", "Russian"), ("de", "German"), ("it", "Italian"),
    ("tr", "Turkish"), ("bn", "Bengali"), ("ta", "Tamil"), ("ne", "Nepali"),
    ("ms", "Malay"), ("fil", "Filipino"),
]

DEFAULTS = {
    "model": "small",
    "threads": max(1, min(4, os.cpu_count() or 2)),
    "max_speed": 1.25,        # preferred maximum time-stretch factor
    "collision_max": 1.5,     # emergency cap, only used to avoid hitting the next clip
    "out_format": "wav",
    "bg_volume": 0.0,         # 0 = no original audio in the output
    "lang": "en",
    "engine": "edge",
    "voices": {},
    "api_keys": {},            # {"gemini": "...", "openai": "..."}  (stored only on this phone)
    "translate_provider": "gemini",   # gemini | openai (Groq / OpenRouter / Cerebras ...) | mymemory (no key)
    "translate_model": "auto",        # Gemini model: auto = newest non-lite flash that the key can use
    "openai": {"preset": "groq", "base": "", "model": "auto"},
    "mymemory_email": "",             # optional: raises MyMemory's daily limit from 5,000 to 50,000 characters
    "stage_rate": {},                 # learned seconds-per-video-second of every stage (finish-time estimate)
    "look": None,                     # blur box + caption settings (see look.py)
    "v_speed": 1.3,           # video mode: EVERY dubbed clip is played at this speed
    "v_max_slow": 2.0,        # video mode: max slow-down of the picture (2.0 = half speed)
    "v_preset": "veryfast",   # x264 speed/size trade-off
    "v_crf": 24,              # x264 quality (lower = better, bigger)
}


def ensure_dirs():
    for d in (APP_DIR, MODEL_DIR, WORK_DIR, TMP_DIR):
        os.makedirs(d, exist_ok=True)


def load_settings():
    ensure_dirs()
    s = dict(DEFAULTS)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            s.update(json.load(f))
    except (OSError, ValueError):
        pass
    return s


def save_settings(s):
    try:
        ensure_dirs()
        tmp = CONFIG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2, ensure_ascii=False)
        try:
            os.chmod(tmp, 0o600)           # API keys live in this file
        except OSError:
            pass
        os.replace(tmp, CONFIG_FILE)
    except OSError:
        pass


def lang_name(code):
    for c, n in LANGS:
        if c == code:
            return n
    return code
