"""Background job runner for the GUI: one job at a time, live progress + log, cancel."""
import contextlib
import threading
import time
import traceback

from . import ui
from .config import ERROR_LOG, ensure_dirs
from .media import ToolError

ORDER = ["Whisper", "Translate", "TTS", "Fit", "Assemble", "Video"]
WEIGHTS = {"Whisper": 30, "Translate": 12, "TTS": 28, "Fit": 4, "Assemble": 3, "Video": 23}
NICE = {"Whisper": "Listening to the video", "Translate": "Translating", "TTS": "Making the dubbed voice",
        "Fit": "Fitting the voice to the picture", "Assemble": "Building the audio track", "Video": "Rendering the video"}


class Cancelled(KeyboardInterrupt):
    """Raised inside the worker when the user presses Cancel (a KeyboardInterrupt, so every
    existing 'stopped by user' handler in the pipeline treats it correctly)."""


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
    def __init__(self, kind, plan):
        self.id = str(int(time.time() * 1000))
        self.kind, self.plan = kind, [s for s in ORDER if s in plan]
        self.state, self.stage, self.pct = "running", "", 0.0
        self.log, self.result, self.error, self.cancel = [], None, None, False
        self.started = time.time()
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
        frac = min(max(done / float(max(total, 1)), 0.0), 1.0)
        base = sum(WEIGHTS[s] for s in self.plan[:self.plan.index(label)])
        whole = float(sum(WEIGHTS[s] for s in self.plan))
        self.stage = NICE.get(label, label)
        self.pct = round(100.0 * (base + WEIGHTS[label] * frac) / whole, 1)

    def snapshot(self):
        with self.lock:
            return {"id": self.id, "kind": self.kind, "state": self.state, "stage": self.stage, "percent": self.pct,
                    "log": self.log[-60:], "result": self.result, "error": self.error,
                    "seconds": int(time.time() - self.started)}


class JobManager:
    def __init__(self):
        self.job = None

    def running(self):
        return bool(self.job and self.job.state == "running")

    def start(self, kind, fn, params, plan):
        if self.running():
            raise ToolError("A job is already running. Wait for it or cancel it first.")
        job = Job(kind, plan)
        self.job = job
        threading.Thread(target=self._run, args=(job, fn, params), daemon=True).start()
        return job

    def cancel(self):
        if self.running():
            self.job.cancel = True
            self.job.add_log("Cancelling ...")

    def snapshot(self):
        return self.job.snapshot() if self.job else {"state": "idle"}

    @staticmethod
    def _run(job, fn, params):
        ui.REPORTER, ui.NONINTERACTIVE = job.report, True
        w = _Log(job)
        try:
            with contextlib.redirect_stdout(w), contextlib.redirect_stderr(w):
                job.result = fn(params)
            job.state, job.pct, job.stage = "done", 100.0, "Finished"
        except KeyboardInterrupt:
            job.state, job.stage = "cancelled", "Cancelled"
            job.add_log("Cancelled. Finished voice clips are kept - starting again continues where it stopped.")
        except ToolError as e:
            job.state, job.error = "error", str(e)
        except Exception as e:                                    # never lose the reason
            ensure_dirs()
            with open(ERROR_LOG, "a", encoding="utf-8") as f:
                f.write(traceback.format_exc() + "\n")
            job.state, job.error = "error", "Unexpected error: %s: %s (details: %s)" % (type(e).__name__, e, ERROR_LOG)
        finally:
            ui.REPORTER, ui.NONINTERACTIVE = None, False
