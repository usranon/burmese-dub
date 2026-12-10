"""Background job runner for the GUI: one job at a time, live progress + log, finish-time estimate, cancel."""
import contextlib
import threading
import time
import traceback

from . import translate, ui
from .config import ERROR_LOG, ensure_dirs
from .media import Cancelled, ToolError, kill_active

ORDER = ["Whisper", "Translate", "TTS", "Fit", "Assemble", "Video"]
WEIGHTS = {"Whisper": 30, "Translate": 12, "TTS": 28, "Fit": 4, "Assemble": 3, "Video": 23}
NICE = {"Whisper": "Listening to the video", "Translate": "Translating", "TTS": "Making the dubbed voice",
        "Fit": "Fitting the voice to the picture", "Assemble": "Building the audio track", "Video": "Rendering the video"}


class _Log:
    def __init__(self, job):
        self.job = job

    def write(self, s):
        for line in str(s).replace("\r", "\n").split("\n"):
            if line.strip():
                self.job.add_log(line.rstrip())
        return len(s)

    def flush(self):
        pass


class Job:
    def __init__(self, kind, plan, video_seconds=0.0, meta=None, rates=None):
        self.id = str(int(time.time() * 1000))
        self.kind, self.plan = kind, [s for s in ORDER if s in plan]
        self.video_seconds, self.meta, self.rates = float(video_seconds or 0), meta or {}, rates or {}
        self.state, self.stage, self.pct = "running", "", 0.0
        self.log, self.result, self.error, self.cancel = [], None, None, False
        self.started = time.time()
        self.stage_key, self.stage_t0, self.stage_frac, self.durations = None, None, 0.0, {}
        self.lock = threading.Lock()

    def add_log(self, line):
        with self.lock:
            self.log.append(line)
            del self.log[:-300]

    def report(self, label, done, total, extra=""):
        if self.cancel:
            raise Cancelled()
        if label not in self.plan:
            return
        now = time.time()
        if label != self.stage_key:
            if self.stage_key:
                self.durations[self.stage_key] = now - self.stage_t0
            self.stage_key, self.stage_t0 = label, now
        frac = min(max(done / float(max(total, 1)), 0.0), 1.0)
        self.stage_frac = frac
        base = sum(WEIGHTS[s] for s in self.plan[:self.plan.index(label)])
        whole = float(sum(WEIGHTS[s] for s in self.plan))
        self.stage = NICE.get(label, label)
        self.pct = round(100.0 * (base + WEIGHTS[label] * frac) / whole, 1)

    def eta(self):
        """Seconds left, or None while it is too early to tell. Uses what earlier jobs taught us about this phone
        (seconds per video second for every stage); otherwise the pace of the current job."""
        if self.state != "running" or self.stage_key not in self.plan:
            return None
        now = time.time()
        cur, f = self.stage_key, self.stage_frac
        stage_el, el = now - self.stage_t0, now - self.started
        vs = self.video_seconds
        pace_ok = f >= 0.04 and stage_el >= 3
        if pace_ok:
            cur_rem = stage_el * (1 - f) / f
        elif cur in self.rates and vs:
            cur_rem = self.rates[cur] * vs * (1 - f)
        else:
            cur_rem = None
        fut, ok = 0.0, cur_rem is not None
        for s in self.plan[self.plan.index(cur) + 1:]:
            if s in self.rates and vs:
                fut += self.rates[s] * vs
            elif pace_ok:
                fut += (stage_el / f) * WEIGHTS[s] / WEIGHTS[cur]
            else:
                ok = False
        if ok:
            return max(0.0, cur_rem + fut)
        if self.pct >= 3 and el >= 15:
            return max(0.0, el * (100 - self.pct) / self.pct)
        return None

    def learn(self):
        """New seconds-per-video-second values from a finished job (blended with the old ones)."""
        out = dict(self.rates)
        if self.stage_key:
            self.durations.setdefault(self.stage_key, time.time() - self.stage_t0)
        if self.video_seconds >= 20:
            for s, d in self.durations.items():
                new = d / self.video_seconds
                out[s] = round(0.5 * out[s] + 0.5 * new, 5) if s in out else round(new, 5)
        return out

    def snapshot(self):
        with self.lock:
            eta = self.eta()
            return {"id": self.id, "kind": self.kind, "state": self.state, "stage": self.stage, "percent": self.pct,
                    "log": self.log[-60:], "result": self.result, "error": self.error, "cancelling": self.cancel and self.state == "running",
                    "seconds": int(time.time() - self.started),
                    "eta": None if eta is None else int(eta), "finish_at": None if eta is None else int(time.time() + eta)}


class JobManager:
    def __init__(self, on_finish=None):
        self.job = None
        self.on_finish = on_finish

    def running(self):
        return bool(self.job and self.job.state == "running")

    def start(self, kind, fn, params, plan, video_seconds=0.0, meta=None, rates=None):
        if self.running():
            raise ToolError("A job is already running. Wait for it or cancel it first.")
        job = Job(kind, plan, video_seconds, meta, rates)
        self.job = job
        threading.Thread(target=self._run, args=(job, fn, params), daemon=True).start()
        return job

    def cancel(self):
        if self.running():
            self.job.cancel = True
            self.job.add_log("Cancelling ...")
            kill_active()                    # stops FFmpeg / Whisper at once

    def snapshot(self):
        return self.job.snapshot() if self.job else {"state": "idle"}

    def _run(self, job, fn, params):
        ui.REPORTER, ui.NONINTERACTIVE = job.report, True
        translate.CANCEL = lambda: job.cancel
        w = _Log(job)
        try:
            with contextlib.redirect_stdout(w), contextlib.redirect_stderr(w):
                job.result = fn(params)
            job.state, job.pct, job.stage = "done", 100.0, "Finished"
        except KeyboardInterrupt:
            job.state, job.stage = "cancelled", "Cancelled"
            job.add_log("Cancelled. Finished voice clips and translated lines are kept - starting again continues.")
        except ToolError as e:
            job.state, job.error = "error", str(e)
        except Exception as e:                                    # never lose the reason
            ensure_dirs()
            with open(ERROR_LOG, "a", encoding="utf-8") as f:
                f.write(traceback.format_exc() + "\n")
            job.state, job.error = "error", "Unexpected error: %s: %s (details: %s)" % (type(e).__name__, e, ERROR_LOG)
        finally:
            ui.REPORTER, ui.NONINTERACTIVE = None, False
            translate.CANCEL = lambda: False
            try:
                if self.on_finish:
                    self.on_finish(job)
            except Exception:
                pass
