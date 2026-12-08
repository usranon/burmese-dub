"""The 'look' of the finished video: a rounded blur box that hides the original captions, and the dubbed
caption that is burned in. Positions and sizes are fractions of the picture (0..1) so they are the same for any
resolution; the GUI edits exactly these numbers."""
import copy
import math
import os
import re
import struct
import zlib

from .media import ToolError, ffmpeg
from .srt_tools import Cue

DEFAULT_LOOK = {
    # blur: rounded rectangle; radius = fraction of the box's shorter side (0.15 = 15%), power 0..1
    "blur": {"enabled": True, "x": 0.05, "y": 0.76, "w": 0.90, "h": 0.20, "radius": 0.15, "power": 0.80},
    # caption: text is centred in this box; size = fraction of the picture's shorter side
    "caption": {"enabled": True, "x": 0.05, "y": 0.76, "w": 0.90, "h": 0.20, "size": 0.05},
}
FONT_DIRS = [os.path.join(os.path.expanduser("~"), ".ai_dubbing", "fonts"), "/system/fonts", "/usr/share/fonts"]
_FONTS = {
    "my": [("notosansmyanmar", "Noto Sans Myanmar"), ("padauk", "Padauk"), ("pyidaungsu", "Pyidaungsu"),
           ("myanmar3", "Myanmar3")],
    "en": [("robotoregular", "Roboto"), ("notosansregular", "Noto Sans"), ("droidsans", "Droid Sans"),
           ("dejavusans.", "DejaVu Sans")],
}
_FONT_DEFAULT = {"my": "Noto Sans Myanmar", "en": "Roboto"}


def _num(v, lo, hi, default):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, v))


def sanitize(look):
    """Merge with the defaults and clamp every number to a sane range."""
    out = copy.deepcopy(DEFAULT_LOOK)
    for part in ("blur", "caption"):
        src = (look or {}).get(part, {}) or {}
        d = out[part]
        d["enabled"] = bool(src.get("enabled", d["enabled"]))
        d["x"] = _num(src.get("x"), 0.0, 0.98, d["x"])
        d["y"] = _num(src.get("y"), 0.0, 0.98, d["y"])
        d["w"] = _num(src.get("w"), 0.02, 1.0 - d["x"], min(d["w"], 1.0 - d["x"]))
        d["h"] = _num(src.get("h"), 0.02, 1.0 - d["y"], min(d["h"], 1.0 - d["y"]))
    b, c = out["blur"], out["caption"]
    b["radius"] = _num((look or {}).get("blur", {}).get("radius"), 0.0, 0.5, b["radius"])
    b["power"] = _num((look or {}).get("blur", {}).get("power"), 0.0, 1.0, b["power"])
    c["size"] = _num((look or {}).get("caption", {}).get("size"), 0.015, 0.2, c["size"])
    return out


def pick_font(lang):
    """(fonts directory or None, font family) for burned-in captions."""
    dirs = [d for d in FONT_DIRS if os.path.isdir(d)]
    for d in dirs:
        try:
            files = [f.lower().replace("-", "").replace("_", "") for f in os.listdir(d)]
        except OSError:
            continue
        for key, fam in _FONTS.get(lang, _FONTS["en"]):
            if any(key in f for f in files):
                return d, fam
    return (dirs[0] if dirs else None), _FONT_DEFAULT.get(lang, "Roboto")


# --------------------------------------------------------------------------- blur box
def blur_geometry(look, W, H):
    """Pixel geometry of the blur box (even numbers, inside the picture)."""
    b = look["blur"]
    x = min(int(W * b["x"]) // 2 * 2, W - 2)
    y = min(int(H * b["y"]) // 2 * 2, H - 2)
    w = max(2, min(int(W * b["w"]) // 2 * 2, (W - x) // 2 * 2))
    h = max(2, min(int(H * b["h"]) // 2 * 2, (H - y) // 2 * 2))
    r = min(int(round(b["radius"] * min(w, h))), min(w, h) // 2)
    sigma = max(1.5, b["power"] * 0.05 * min(W, H))
    return {"x": x, "y": y, "w": w, "h": h, "r": r, "sigma": sigma}


def write_mask(path, w, h, r):
    """8-bit grayscale PNG: white inside a rounded rectangle, black outside, anti-aliased corners."""
    rows = []
    for y in range(h):
        dy = max(r - y, y - (h - 1 - r), 0)
        if dy == 0:
            rows.append(b"\x00" + b"\xff" * w)
            continue
        row = bytearray(b"\x00")
        for x in range(w):
            dx = max(r - x, x - (w - 1 - r), 0)
            if dx == 0:
                row.append(255)
            else:
                d = math.hypot(dx, dy) - r
                row.append(int(255 * min(1.0, max(0.0, 0.5 - d))))
        rows.append(bytes(row))

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)) \
        + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)


# --------------------------------------------------------------------------- caption text
_STRONG = re.compile(r"(?<=[\u104b.!?\uff01\uff1f\u3002\u2026])\s*")


def caption_limit(lang, look, W, H):
    """Most characters that should be on screen at once (a box-sized chunk, at most 3 lines)."""
    c = look["caption"]
    px = max(8.0, c["size"] * min(W, H))
    lines = max(1, min(3, int((c["h"] * H) / (px * 1.3))))
    per_line = (c["w"] * W * 0.94) / (px * (0.75 if lang == "my" else 0.55))
    return max(10, int(min(per_line * lines * 0.85, 34 if lang == "my" else 46)))


def split_caption(text, limit):
    """Short chunks (sentence ends first, then packed by words). Never drops or reorders text."""
    chunks = []
    for part in (p for p in _STRONG.split(" ".join(text.split())) if p):
        cur = ""
        for tk in part.split():
            if cur and len(cur) + 1 + len(tk) > limit:
                chunks.append(cur)
                cur = tk
            else:
                cur = (cur + " " + tk) if cur else tk
        if cur:
            chunks.append(cur)
    merged = []
    for c in chunks:
        if merged and len(c) < 8 and len(merged[-1]) + 1 + len(c) <= limit + 6:
            merged[-1] += " " + c
        else:
            merged.append(c)
    return merged or [text.strip()]


def caption_cues(plan, total, limit):
    """One cue per chunk, spread over the time the voice is speaking (NEW timeline)."""
    cues, n = [], 0
    for k, p in enumerate(plan):
        nxt = plan[k + 1]["new_start"] if k + 1 < len(plan) else total
        start = p["new_start"]
        end_all = max(min(nxt - 0.03, start + p["dur_final"] + 0.3), start + 0.3)
        chunks = split_caption(p["text"], limit)
        tot = float(sum(len(c) for c in chunks)) or 1.0
        t, span = start, end_all - start
        for c in chunks:
            d = span * len(c) / tot
            n += 1
            cues.append(Cue(n, t, t + d, c))
            t += d
    return cues


def _ass_time(t):
    cs = int(round(max(t, 0.0) * 100))
    return "%d:%02d:%02d.%02d" % (cs // 360000, cs // 6000 % 60, cs // 100 % 60, cs % 100)


def write_ass(path, cues, offset, W, H, look, lang):
    """ASS caption file for one render piece. Times are shifted by `offset` (start of the piece)."""
    c = look["caption"]
    _, fam = pick_font(lang)
    px = max(8, int(round(c["size"] * min(W, H))))
    outline = max(1.5, round(px * 0.07, 1))
    x0, x1 = int(c["x"] * W), int((c["x"] + c["w"]) * W)
    cx, cy = (x0 + x1) // 2, int((c["y"] + c["h"] / 2.0) * H)
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: %d\nPlayResY: %d\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Default,%s,%d,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,%s,0,5,0,0,0,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            % (W, H, fam, px, outline))
    with open(path, "w", encoding="utf-8") as f:
        f.write(head)
        for cue in cues:
            s, e = cue.start - offset, cue.end - offset
            if e <= 0:
                continue
            text = cue.text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", "\\N")
            f.write("Dialogue: 0,%s,%s,Default,,%d,%d,0,,{\\an5\\pos(%d,%d)}%s\n"
                    % (_ass_time(max(s, 0)), _ass_time(e), x0, W - x1, cx, cy, text))


# --------------------------------------------------------------------------- filter chain
def post_chain(look, geo, flip, ass_name, fontsdir):
    """Filter statements that turn [vb] into [v]:  blur box -> (mirror) -> captions.
    The blur is applied BEFORE the mirror (so it follows the original captions), the captions AFTER it
    (so the text never reads backwards). Needs the mask as input 1 when the blur is on. '' = nothing to do."""
    stages = []
    if look["blur"]["enabled"]:
        stages.append(lambda a, b: (
            "[%s]split[m][n];[n]crop=w=%d:h=%d:x=%d:y=%d,gblur=sigma=%.2f:steps=2[bl];[1:v]format=gray[mk];"
            "[bl][mk]alphamerge[br];[m][br]overlay=x=%d:y=%d:shortest=1[%s]"
            % (a, geo["w"], geo["h"], geo["x"], geo["y"], geo["sigma"], geo["x"], geo["y"], b)))
    if flip:
        stages.append(lambda a, b: "[%s]hflip[%s]" % (a, b))
    if look["caption"]["enabled"] and ass_name:
        stages.append(lambda a, b: "[%s]ass=%s%s[%s]" % (a, ass_name, (":fontsdir=%s" % fontsdir) if fontsdir else "", b))
    parts, cur = [], "vb"
    for i, st in enumerate(stages):
        nxt = "v" if i == len(stages) - 1 else "p%d" % i
        parts.append(st(cur, nxt))
        cur = nxt
    return ";\n".join(parts)


def render_preview(video, t, look, lang, sample_text, size, out_jpg, wd, max_width=720):
    """One frame with the REAL blur box and caption (same filters as the final render)."""
    W, H = size
    look = sanitize(look)
    geo = blur_geometry(look, W, H)
    os.makedirs(wd, exist_ok=True)
    args = ["-ss", "%.3f" % max(t, 0), "-i", video]
    if look["blur"]["enabled"]:
        mask = os.path.join(wd, "preview_mask.png")
        write_mask(mask, geo["w"], geo["h"], geo["r"])
        args += ["-i", "preview_mask.png"]
    ass_name = None
    if look["caption"]["enabled"]:
        ass_name = "preview.ass"
        write_ass(os.path.join(wd, ass_name), [Cue(1, 0.0, 60.0, sample_text)], 0.0, W, H, look, lang)
    fdir, _ = pick_font(lang)
    post = post_chain(look, geo, False, ass_name, fdir)
    scale = "scale='min(%d,iw)':-2" % max_width
    graph = "[0:v:0]null[vb];" + (post.replace("[v]", "[vfull]") + ";[vfull]" if post else "[vb]") + scale + "[v]"
    ffmpeg(args + ["-filter_complex", graph, "-map", "[v]", "-frames:v", "1", "-q:v", "3", out_jpg],
           "preview", cwd=wd)
    return out_jpg
