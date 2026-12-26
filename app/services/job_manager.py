"""非同步稽核背景任務與 SSE 事件管理模組

負責追蹤背景稽核任務狀態、進度百分比與步驟訊息，並支援多個 SSE 訂閱者即時接收更新。
"""

import asyncio
import contextlib
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Literal

JobStatus = Literal["pending", "running", "completed", "failed"]


@dataclass
class AuditJob:
    job_id: str
    status: JobStatus = "pending"
    progress: int = 0
    step: str = "任務排隊中..."
    result: dict | None = None
    error: str | None = None
    created_at: float = field(default_factory=time.monotonic)
    updated_at: float = field(default_factory=time.monotonic)
    subscribers: list[asyncio.Queue[dict]] = field(default_factory=list)

    def snapshot(self) -> dict:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "progress": self.progress,
            "step": self.step,
            "result": self.result,
            "error": self.error,
        }


class JobManager:
    """記憶體型非同步任務管理器（含容量上限與 TTL 自動清理）。"""

    def __init__(self, max_jobs: int = 100, ttl_seconds: int = 3600):
        self._max_jobs = max_jobs
        self._ttl_seconds = ttl_seconds
        self._jobs: dict[str, AuditJob] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._lock = asyncio.Lock()

    def _evict_expired_locked(self) -> None:
        now = time.monotonic()
        expired_ids = [
            jid
            for jid, job in self._jobs.items()
            if job.status in ("completed", "failed") and (now - job.updated_at) > self._ttl_seconds
        ]
        for jid in expired_ids:
            self._jobs.pop(jid, None)

        if len(self._jobs) >= self._max_jobs:
            finished = sorted(
                (j for j in self._jobs.values() if j.status in ("completed", "failed")),
                key=lambda j: j.updated_at,
            )
            while len(self._jobs) >= self._max_jobs and finished:
                oldest = finished.pop(0)
                self._jobs.pop(oldest.job_id, None)

    async def create_job(self) -> AuditJob:
        async with self._lock:
            self._evict_expired_locked()
            job_id = uuid.uuid4().hex
            job = AuditJob(job_id=job_id)
            self._jobs[job_id] = job
            return job

    def get_job(self, job_id: str) -> AuditJob | None:
        return self._jobs.get(job_id)

    def register_task(self, job_id: str, task: asyncio.Task) -> None:
        self._tasks[job_id] = task

        def _cleanup(_t: asyncio.Task) -> None:
            self._tasks.pop(job_id, None)

        task.add_done_callback(_cleanup)

    def _broadcast(self, job: AuditJob) -> None:
        payload = job.snapshot()
        for q in list(job.subscribers):
            if q.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(payload)

    async def update_progress(self, job_id: str, progress: int, step: str, status: JobStatus = "running") -> None:
        job = self._jobs.get(job_id)
        if not job:
            return
        job.status = status
        job.progress = max(0, min(100, progress))
        job.step = step
        job.updated_at = time.monotonic()
        self._broadcast(job)

    async def complete_job(self, job_id: str, result: dict) -> None:
        job = self._jobs.get(job_id)
        if not job:
            return
        job.status = "completed"
        job.progress = 100
        job.step = result.get("message", "稽核完成")
        job.result = result
        job.updated_at = time.monotonic()
        self._broadcast(job)

    async def fail_job(self, job_id: str, error: str) -> None:
        job = self._jobs.get(job_id)
        if not job:
            return
        job.status = "failed"
        job.step = "稽核失敗"
        job.error = error
        job.updated_at = time.monotonic()
        self._broadcast(job)

    async def subscribe(self, job_id: str) -> AsyncIterator[dict | None]:
        """訂閱任務進度；若超過 heartbeat 時間無更新則 yield None 供 SSE 發送 keepalive。"""
        job = self._jobs.get(job_id)
        if not job:
            return

        queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=32)
        job.subscribers.append(queue)
        try:
            initial = job.snapshot()
            yield initial
            if initial["status"] in ("completed", "failed"):
                return

            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except TimeoutError:
                    yield None
                    continue
                yield event
                if event["status"] in ("completed", "failed"):
                    return
        finally:
            if queue in job.subscribers:
                job.subscribers.remove(queue)

    async def cancel_all(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
