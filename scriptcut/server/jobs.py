"""Background jobs (transcribe, attach, export, setup) with plain-language progress steps."""
from __future__ import annotations

import logging
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, Optional

log = logging.getLogger(__name__)


class JobError(Exception):
    """An error whose message is shown to the user as written."""


class Report:
    def __init__(self, job: Dict[str, Any], lock: threading.Lock):
        self._job, self._lock = job, lock

    def __call__(self, progress: Optional[float] = None, step: Optional[str] = None) -> None:
        with self._lock:
            if progress is not None:
                self._job["progress"] = round(max(self._job["progress"], min(1.0, float(progress))), 4)
            if step is not None and step != self._job["step"]:
                self._job["step"] = step
                self._job["steps_seen"].append(step)


class Jobs:
    def __init__(self, workers: int = 2):
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._upload_at = float("-inf")
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="scriptcut-job")

    def start(self, kind: str, fn: Callable[[Report], Any]) -> str:
        job_id = self._start(kind, fn, exclusive=False)
        assert job_id is not None
        return job_id

    def start_exclusive(self, kind: str, fn: Callable[[Report], Any]) -> Optional[str]:
        """Start the job only if no job of this kind is queued or running; else return None."""
        return self._start(kind, fn, exclusive=True)

    def _start(self, kind, fn, exclusive) -> Optional[str]:
        job_id = uuid.uuid4().hex
        job = {"id": job_id, "kind": kind, "state": "queued", "progress": 0.0, "step": "Waiting",
               "steps_seen": [], "error": None, "result": None}
        with self._lock:
            if exclusive and self._busy_locked(kind):
                return None
            self._jobs[job_id] = job
        self._pool.submit(self._run, job, fn)
        return job_id

    def _busy_locked(self, kinds) -> bool:
        kinds = (kinds,) if isinstance(kinds, str) else tuple(kinds)
        return any(j["kind"] in kinds and j["state"] in ("queued", "running") for j in self._jobs.values())

    def _run(self, job, fn) -> None:
        report = Report(job, self._lock)
        with self._lock:
            job["state"] = "running"
        try:
            result = fn(report)
        except JobError as exc:
            with self._lock:
                job.update(state="error", error=str(exc))
            return
        except Exception:
            log.error("Job %s failed:\n%s", job["kind"], traceback.format_exc())
            with self._lock:
                job.update(state="error", error="Something went wrong. Please try again.")
            return
        with self._lock:
            job.update(state="done", progress=1.0, result=result)
            if job["step"] != "Done":
                job["step"] = "Done"
                job["steps_seen"].append("Done")

    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job, steps_seen=list(job["steps_seen"])) if job else None

    def uploading(self) -> None:
        self._upload_at = time.monotonic()

    def active(self) -> bool:
        """Any job is waiting or running, or a file is still arriving."""
        with self._lock:
            return time.monotonic() - self._upload_at < 10 or any(j["state"] in ("queued", "running") for j in self._jobs.values())

    def busy(self, kind) -> bool:
        """kind: one kind, or a tuple of kinds."""
        with self._lock:
            return self._busy_locked(kind)
