"""Project history shown on the home screen. Entries (and leftover work folders) are deleted after 7 days.
Finished videos and translated SRT files next to your video are NEVER deleted."""
import json
import os
import shutil
import threading
import time

from . import config

KEEP_DAYS = 7
_LOCK = threading.Lock()


def _load():
    try:
        with open(config.HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(items):
    config.ensure_dirs()
    tmp = config.HISTORY_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False)
    os.replace(tmp, config.HISTORY_FILE)


def purge(now=None, work_dir=None):
    """Drop entries older than KEEP_DAYS and delete work folders nobody touched for KEEP_DAYS."""
    now = now or time.time()
    limit = now - KEEP_DAYS * 86400
    with _LOCK:
        items = _load()
        keep = [e for e in items if e.get("started", now) >= limit]
        if len(keep) != len(items):
            _save(keep)
    wd = work_dir or config.WORK_DIR
    try:
        for name in os.listdir(wd):
            path = os.path.join(wd, name)
            if name != "preview" and os.path.isdir(path) and os.path.getmtime(path) < limit:
                shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass
    return len(items) - len(keep)


def all_items(now=None):
    purge(now)
    with _LOCK:
        return sorted(_load(), key=lambda e: e.get("started", 0), reverse=True)


def add(entry):
    with _LOCK:
        items = _load()
        items.append(entry)
        _save(items)


def update(entry_id, **kw):
    with _LOCK:
        items = _load()
        for e in items:
            if e.get("id") == entry_id:
                e.update(kw)
        _save(items)


def remove(entry_id):
    with _LOCK:
        _save([e for e in _load() if e.get("id") != entry_id])
