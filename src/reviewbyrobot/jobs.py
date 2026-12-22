"""A small durable job queue on SQLite, run by in-process asyncio workers.

- Claiming is a single `UPDATE … RETURNING`, so it is atomic even with several workers.
- Jobs with the same `concurrency_key` never run at the same time (one job per PR).
- A queued job with the same `dedupe_key` is not enqueued twice.
- Failed jobs retry with exponential backoff up to `max_attempts`.
- Jobs left `running` by a crash are re-queued at startup.
"""

from __future__ import annotations

import asyncio
import logging
import traceback
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from reviewbyrobot.db.models import Job, utcnow

log = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any]], Awaitable[None]]

_CLAIM = text(
    """
    UPDATE jobs SET status = 'running', started_at = :now, attempts = attempts + 1
    WHERE id = (
        SELECT id FROM jobs
        WHERE status = 'queued' AND run_after <= :now
          AND (concurrency_key IS NULL OR concurrency_key NOT IN (
                SELECT concurrency_key FROM jobs
                WHERE status = 'running' AND concurrency_key IS NOT NULL))
        ORDER BY run_after, id
        LIMIT 1
    )
    RETURNING id, kind, payload, attempts, max_attempts
    """
)


class JobQueue:
    def __init__(
        self,
        sessions: async_sessionmaker,
        *,
        concurrency: int = 4,
        poll_interval_s: float = 1.0,
        backoff_base_s: float = 10.0,
    ) -> None:
        self._sessions = sessions
        self._handlers: dict[str, Handler] = {}
        self._concurrency = concurrency
        self._poll_interval_s = poll_interval_s
        self._backoff_base_s = backoff_base_s
        self._wakeup = asyncio.Event()
        self._workers: list[asyncio.Task[None]] = []

    def handler(self, kind: str) -> Callable[[Handler], Handler]:
        def register(fn: Handler) -> Handler:
            self._handlers[kind] = fn
            return fn

        return register

    async def enqueue(
        self,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        concurrency_key: str | None = None,
        dedupe_key: str | None = None,
        delay_s: float = 0,
        max_attempts: int = 3,
    ) -> int:
        async with self._sessions.begin() as session:
            if dedupe_key is not None:
                existing = await session.scalar(
                    select(Job.id).where(Job.dedupe_key == dedupe_key, Job.status == "queued")
                )
                if existing is not None:
                    return existing
            job = Job(
                kind=kind,
                payload=payload or {},
                status="queued",
                attempts=0,
                max_attempts=max_attempts,
                concurrency_key=concurrency_key,
                dedupe_key=dedupe_key,
                run_after=utcnow() + timedelta(seconds=delay_s),
            )
            session.add(job)
            await session.flush()
            job_id = job.id
        self._wakeup.set()
        return job_id

    async def busy(self) -> int:
        """How many jobs are running or due. One for later, such as the daily cleanup, isn't."""
        due = (Job.status == "queued") & (Job.run_after <= utcnow())
        async with self._sessions() as session:
            count = select(func.count()).select_from(Job).where((Job.status == "running") | due)
            return await session.scalar(count) or 0

    async def recover(self) -> int:
        """Re-queue jobs a previous process left running."""
        async with self._sessions.begin() as session:
            result = await session.execute(
                update(Job).where(Job.status == "running").values(status="queued")
            )
            return result.rowcount or 0

    async def _claim(self) -> tuple[int, str, dict[str, Any], int, int] | None:
        async with self._sessions.begin() as session:
            # Raw SQL bypasses SQLAlchemy's type processing, so pass the timestamp in the same
            # text format its SQLite DateTime type stores.
            now = utcnow().strftime("%Y-%m-%d %H:%M:%S.%f")
            row = (await session.execute(_CLAIM, {"now": now})).first()
        if row is None:
            return None
        job_id, kind, payload, attempts, max_attempts = row
        if isinstance(payload, str):
            import json

            payload = json.loads(payload)
        return job_id, kind, payload, attempts, max_attempts

    async def _finish(self, job_id: int, *, error: str | None, retry_in_s: float | None) -> None:
        values: dict[str, Any] = {"error": error}
        if error is None:
            values |= {"status": "done", "finished_at": utcnow()}
        elif retry_in_s is not None:
            values |= {"status": "queued", "run_after": utcnow() + timedelta(seconds=retry_in_s)}
        else:
            values |= {"status": "failed", "finished_at": utcnow()}
        async with self._sessions.begin() as session:
            await session.execute(update(Job).where(Job.id == job_id).values(**values))
        self._wakeup.set()

    async def run_one(self) -> bool:
        """Claim and run a single job. Returns False if nothing was runnable."""
        claimed = await self._claim()
        if claimed is None:
            return False
        job_id, kind, payload, attempts, max_attempts = claimed
        handler = self._handlers.get(kind)
        if handler is None:
            await self._finish(job_id, error=f"no handler for job kind {kind!r}", retry_in_s=None)
            return True
        try:
            await handler(payload)
        except Exception:
            error = traceback.format_exc()
            log.warning("job %s (%s) failed, attempt %s/%s", job_id, kind, attempts, max_attempts)
            retry = self._backoff_base_s * 2 ** (attempts - 1) if attempts < max_attempts else None
            await self._finish(job_id, error=error, retry_in_s=retry)
        else:
            await self._finish(job_id, error=None, retry_in_s=None)
        return True

    async def _worker(self) -> None:
        while True:
            try:
                ran = await self.run_one()
            except Exception:
                log.exception("job worker error")
                ran = False
            if not ran:
                self._wakeup.clear()
                try:
                    async with asyncio.timeout(self._poll_interval_s):
                        await self._wakeup.wait()
                except TimeoutError:
                    pass

    async def start(self) -> None:
        recovered = await self.recover()
        if recovered:
            log.info("re-queued %s interrupted jobs", recovered)
        self._workers = [asyncio.create_task(self._worker()) for _ in range(self._concurrency)]

    async def stop(self) -> None:
        for task in self._workers:
            task.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers = []
