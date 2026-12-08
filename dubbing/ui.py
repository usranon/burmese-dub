"""Small terminal UI helpers: prompts, progress bar, file browser."""
import os
import sys
import time

from .config import HOME


REPORTER = None         # set by the GUI server: fn(label, done, total, extra)
NONINTERACTIVE = False  # GUI jobs: every question is answered with its default


def ask(prompt, default=None):
    if NONINTERACTIVE:
        return "" if default is None else str(default)
    suffix = " [%s]" % default if default not in (None, "") else ""
    try:
        v = input("%s%s: " % (prompt, suffix)).strip()
    except EOFError:
        raise KeyboardInterrupt
    return v if v else ("" if default is None else str(default))


def yes_no(prompt, default=True):
    d = "Y/n" if default else "y/N"
    while True:
        v = ask("%s (%s)" % (prompt, d)).lower()
        if not v:
            return default
        if v in ("y", "yes"):
            return True
        if v in ("n", "no"):
            return False


def choose(title, options, default=0):
    """Numbered menu. Returns the chosen index."""
    print("\n" + title)
    for i, o in enumerate(options, 1):
        print("  %2d. %s" % (i, o))
    while True:
        v = ask("Select", default + 1)
        if v.isdigit() and 1 <= int(v) <= len(options):
            return int(v) - 1
        print("  Please enter a number from 1 to %d." % len(options))


def ask_float(prompt, default, lo, hi):
    while True:
        v = ask(prompt, default)
        try:
            f = float(v)
            if lo <= f <= hi:
                return f
        except ValueError:
            pass
        print("  Enter a number between %s and %s." % (lo, hi))


def bar(label, done, total, extra=""):
    if REPORTER:
        REPORTER(label, done, total, extra)
        return
    total = max(total, 1)
    frac = min(done / float(total), 1.0)
    fill = int(20 * frac)
    sys.stdout.write("\r%s [%s%s] %5.1f%% %s\x1b[K" % (label, "#" * fill, "." * (20 - fill), frac * 100, extra))
    sys.stdout.flush()
    if done >= total:
        sys.stdout.write("\n")
        sys.stdout.flush()


def _roots():
    cands = [os.path.join(HOME, "storage", "shared"), "/storage/emulated/0", "/sdcard", os.getcwd(), HOME]
    return [p for p in cands if os.path.isdir(p)]


def pick_file(title, exts=None, start=None):
    """Tiny file browser. Returns an absolute path or None if cancelled."""
    roots = _roots()
    cur = start if start and os.path.isdir(start) else (roots[0] if roots else HOME)
    if not os.path.isdir(os.path.join(HOME, "storage")) and not os.path.isdir("/storage/emulated/0"):
        print("\nTip: run 'termux-setup-storage' once to access your phone's files.")
    print("\n" + title)
    print("Type a number to open a folder / pick a file, or paste a full path.")
    print("Commands: u = up, n / p = next / previous page, q = cancel")
    page, PAGE = 0, 15
    while True:
        try:
            names = sorted(os.listdir(cur), key=str.lower)
        except OSError as e:
            print("Cannot open %s: %s" % (cur, e))
            cur = os.path.dirname(cur) or "/"
            continue
        dirs = [n for n in names if not n.startswith(".") and os.path.isdir(os.path.join(cur, n))]
        files = [n for n in names if not n.startswith(".") and os.path.isfile(os.path.join(cur, n))
                 and (exts is None or os.path.splitext(n)[1].lower() in exts)]
        entries = [(d, True) for d in dirs] + [(f, False) for f in files]
        pages = max(1, (len(entries) + PAGE - 1) // PAGE)
        page = max(0, min(page, pages - 1))
        print("\nFolder: %s" % cur)
        if not entries:
            print("  (nothing to show here)")
        for i, (n, isdir) in enumerate(entries[page * PAGE:(page + 1) * PAGE], page * PAGE + 1):
            print("  %3d. %s%s" % (i, n[:60], "/" if isdir else ""))
        if pages > 1:
            print("  -- page %d/%d --" % (page + 1, pages))
        s = ask(">").strip().strip("'\"")
        if not s:
            continue
        low = s.lower()
        if low == "q":
            return None
        if low == "u":
            cur, page = os.path.dirname(cur.rstrip("/")) or "/", 0
        elif low == "n":
            page += 1
        elif low == "p":
            page -= 1
        elif s.isdigit():
            n = int(s) - 1
            if 0 <= n < len(entries):
                name, isdir = entries[n]
                if isdir:
                    cur, page = os.path.join(cur, name), 0
                else:
                    return os.path.abspath(os.path.join(cur, name))
            else:
                print("  No such entry.")
        else:
            p = os.path.abspath(os.path.expanduser(s))
            if os.path.isdir(p):
                cur, page = p, 0
            elif os.path.isfile(p):
                return p
            else:
                print("  Path not found: %s" % p)


def _storage_root():
    for p in (os.path.join(HOME, "storage", "shared"), "/storage/emulated/0", "/sdcard"):
        if os.path.isdir(p):
            return p
    return None


def find_recent(exts, count=10, root=None, max_depth=6):
    """Newest `count` files with one of `exts` under the phone's shared storage."""
    root = root or _storage_root()
    if not root:
        return []
    found = []
    base_depth = root.rstrip("/").count("/")
    for d, dirs, files in os.walk(root):
        if d.count("/") - base_depth >= max_depth:
            dirs[:] = []
        dirs[:] = [x for x in dirs if not x.startswith(".") and x != "Android"]
        for f in files:
            if f.startswith(".") or "_dubbed_" in f or os.path.splitext(f)[1].lower() not in exts:
                continue
            p = os.path.join(d, f)
            try:
                st = os.stat(p)
            except OSError:
                continue
            found.append((st.st_mtime, st.st_size, p))
    found.sort(reverse=True)
    return found[:count]


def _when(m):
    now = time.time()
    day = lambda t: time.strftime("%Y%m%d", time.localtime(t))
    if day(m) == day(now):
        return "today " + time.strftime("%H:%M", time.localtime(m))
    if day(m) == day(now - 86400):
        return "yesterday " + time.strftime("%H:%M", time.localtime(m))
    return time.strftime("%d %b %Y", time.localtime(m))


def pick_recent(title, exts, start=None, count=10, browse_exts=None):
    """Show the newest files first. Number = pick, b = browse folders, r = search again, q = cancel.
    A full path can also be pasted."""
    root = _storage_root()
    while True:
        print("\n" + title)
        print("Searching your phone ...")
        items = find_recent(exts, count, root)
        if not items:
            print("No matching files found - opening the folder browser.")
            return pick_file(title, browse_exts or exts, start)
        print("Your %d most recent (newest first):" % len(items))
        for i, (m, size, path) in enumerate(items, 1):
            rel = os.path.relpath(path, root) if root else path
            if len(rel) > 46:
                rel = "..." + rel[-43:]
            print("  %2d. %s" % (i, rel))
            print("      %.1f MB, %s" % (size / 1e6, _when(m)))
        print("  b = browse folders   r = search again   q = cancel   (or paste a full path)")
        while True:
            s = ask(">").strip().strip("'\"")
            low = s.lower()
            if low == "q":
                return None
            if low == "r":
                break
            if low == "b":
                return pick_file(title, browse_exts or exts, start)
            if s.isdigit() and 1 <= int(s) <= len(items):
                return items[int(s) - 1][2]
            if s:
                p = os.path.abspath(os.path.expanduser(s))
                if os.path.isfile(p):
                    return p
                print("  Enter a number from the list, b, r, q or a valid file path.")
