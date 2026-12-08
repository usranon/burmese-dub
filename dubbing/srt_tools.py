"""SRT reading, writing, validation and repair."""
import re
from dataclasses import dataclass

_TS = r"(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})"
TIMING_RE = re.compile(r"^\s*" + _TS + r"\s*-->\s*" + _TS)


@dataclass
class Cue:
    index: int
    start: float
    end: float
    text: str
    number_missing: bool = False


@dataclass
class Issue:
    level: str   # "error" or "warn"
    where: str
    msg: str


def to_seconds(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000.0


def fmt_ts(sec):
    total = int(round(max(sec, 0) * 1000))
    h, rem = divmod(total, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


def read_text(path):
    with open(path, "rb") as f:
        raw = f.read()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace")


def parse_srt(text):
    """Tolerant parser (handles Gemini quirks: code fences, '.' milliseconds,
    missing blank lines, missing numbers). Returns (cues, issues)."""
    issues = []
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    tpos = [i for i, l in enumerate(lines) if "-->" in l]
    cues = []
    if not tpos:
        return cues, [Issue("error", "file", "No timestamp lines ('00:00:01,000 --> 00:00:03,000') found.")]

    # number of the first cue: last non-empty line before first timing line
    first_num = None
    for j in range(tpos[0] - 1, -1, -1):
        if lines[j].strip():
            if lines[j].strip().isdigit():
                first_num = int(lines[j].strip())
            break

    next_num = first_num
    for k, i in enumerate(tpos):
        this_num = next_num
        nxt = tpos[k + 1] if k + 1 < len(tpos) else len(lines)
        body = [l.strip() for l in lines[i + 1:nxt] if not l.strip().startswith("```")]
        while body and not body[-1]:
            body.pop()
        next_num = None
        if k + 1 < len(tpos) and body and body[-1].isdigit():
            next_num = int(body.pop())
        body = [l for l in body if l]
        m = TIMING_RE.match(lines[i])
        if not m:
            issues.append(Issue("error", "line %d" % (i + 1), "Bad timestamp line: %r" % lines[i].strip()[:60]))
            continue
        g = m.groups()
        start = to_seconds(*g[:4])
        end = to_seconds(*g[4:])
        cues.append(Cue(index=this_num if this_num is not None else len(cues) + 1,
                        start=start, end=end, text="\n".join(body),
                        number_missing=this_num is None))
    return cues, issues


def load_srt(path):
    return parse_srt(read_text(path))


def validate(cues, duration=None):
    issues = []
    if not cues:
        return [Issue("error", "file", "No usable subtitle entries found.")]
    prev = None
    seen = set()
    numbering_reported = False
    for pos, c in enumerate(cues, 1):
        w = "entry %d (#%s)" % (pos, c.index)
        if c.number_missing:
            if not numbering_reported:
                issues.append(Issue("warn", w, "Subtitle number missing (numbers will be reassigned)."))
                numbering_reported = True
        elif c.index != pos and not numbering_reported:
            issues.append(Issue("warn", w, "Numbering differs from position %d - lines may be missing "
                                           "or numbers changed from here on." % pos))
            numbering_reported = True
        if c.index in seen:
            issues.append(Issue("warn", w, "Duplicate subtitle number."))
        seen.add(c.index)
        if c.end <= c.start:
            issues.append(Issue("error", w, "End time (%s) is not after start time (%s)."
                                % (fmt_ts(c.end), fmt_ts(c.start))))
        if not c.text.strip():
            issues.append(Issue("warn", w, "No dialogue text (will stay silent)."))
        if prev is not None:
            if c.start < prev.start:
                issues.append(Issue("error", w, "Not chronological: starts at %s, before the previous entry (%s)."
                                    % (fmt_ts(c.start), fmt_ts(prev.start))))
            elif c.start < prev.end - 0.001:
                issues.append(Issue("warn", w, "Overlaps the previous entry by %.2f s (speech will be sped up "
                                               "or mixed to avoid collisions)." % (prev.end - c.start)))
        if duration and c.start >= duration:
            issues.append(Issue("warn", w, "Starts at %s, after the end of the original audio - will be skipped."
                                % fmt_ts(c.start)))
        prev = c
    return issues


def compare_with_original(orig, trans, tol=0.05):
    issues = []
    if len(orig) != len(trans):
        issues.append(Issue("warn", "compare", "Original SRT has %d entries, translated has %d."
                            % (len(orig), len(trans))))
    bad = 0
    for o, t in zip(orig, trans):
        if abs(o.start - t.start) > tol or abs(o.end - t.end) > tol:
            bad += 1
            if bad <= 5:
                issues.append(Issue("warn", "entry #%s" % t.index,
                                    "Timestamps differ from the original SRT (%s vs %s)."
                                    % (fmt_ts(t.start), fmt_ts(o.start))))
    if bad > 5:
        issues.append(Issue("warn", "compare", "... and %d more entries with different timestamps." % (bad - 5)))
    return issues


def autofix(cues):
    """Sort by start time, repair non-positive durations, renumber."""
    out = sorted(cues, key=lambda c: (c.start, c.end))
    fixed = []
    for n, c in enumerate(out, 1):
        end = c.end if c.end > c.start else c.start + 1.0
        fixed.append(Cue(n, c.start, end, c.text))
    return fixed


def write_srt(cues, path):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for n, c in enumerate(cues, 1):
            f.write("%d\n%s --> %s\n%s\n\n" % (n, fmt_ts(c.start), fmt_ts(c.end), c.text.strip()))
    import os
    os.replace(tmp, path)
