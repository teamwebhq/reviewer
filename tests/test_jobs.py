from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import select

from reviewbyrobot.db import make_engine, make_sessionmaker, run_migrations
from reviewbyrobot.db.models import Job
from reviewbyrobot.jobs import JobQueue


@pytest.fixture
async def sessions(tmp_path: Path):
    db = tmp_path / "test.db"
    run_migrations(db)
    engine = make_engine(db)
    yield make_sessionmaker(engine)
    await engine.dispose()


async def job(sessions, job_id: int) -> Job:
    async with sessions() as session:
        return await session.get(Job, job_id)


async def test_runs_a_job(sessions) -> None:
    queue = JobQueue(sessions)
    seen = []

    @queue.handler("echo")
    async def echo(payload):
        seen.append(payload["value"])

    job_id = await queue.enqueue("echo", {"value": 42})
    assert await queue.run_one()
    assert seen == [42]
    assert (await job(sessions, job_id)).status == "done"
    assert not await queue.run_one()


async def test_dedupe_key(sessions) -> None:
    queue = JobQueue(sessions)
    first = await queue.enqueue("x", dedupe_key="pr-1")
    second = await queue.enqueue("x", dedupe_key="pr-1")
    assert first == second


async def test_concurrency_key_serializes(sessions) -> None:
    queue = JobQueue(sessions)
    release = asyncio.Event()
    running = []

    @queue.handler("slow")
    async def slow(payload):
        running.append(payload["n"])
        await release.wait()

    await queue.enqueue("slow", {"n": 1}, concurrency_key="pr-1")
    await queue.enqueue("slow", {"n": 2}, concurrency_key="pr-1")
    await queue.enqueue("slow", {"n": 3}, concurrency_key="pr-2")

    first = asyncio.create_task(queue.run_one())
    await asyncio.sleep(0.1)
    # Job 2 shares pr-1's key and must wait; job 3 (pr-2) can start.
    third = asyncio.create_task(queue.run_one())
    await asyncio.sleep(0.1)
    assert sorted(running) == [1, 3]
    release.set()
    await asyncio.gather(first, third)
    assert await queue.run_one()
    assert running == [1, 3, 2]


async def test_retries_with_backoff_then_fails(sessions) -> None:
    queue = JobQueue(sessions, backoff_base_s=0)
    attempts = 0

    @queue.handler("flaky")
    async def flaky(payload):
        nonlocal attempts
        attempts += 1
        raise RuntimeError("boom")

    job_id = await queue.enqueue("flaky", max_attempts=2)
    assert await queue.run_one()
    assert (await job(sessions, job_id)).status == "queued"
    assert await queue.run_one()
    failed = await job(sessions, job_id)
    assert failed.status == "failed"
    assert "boom" in failed.error
    assert attempts == 2


async def test_unknown_kind_fails_without_retry(sessions) -> None:
    queue = JobQueue(sessions)
    job_id = await queue.enqueue("nobody-handles-this")
    assert await queue.run_one()
    assert (await job(sessions, job_id)).status == "failed"


async def test_recover_requeues_running_jobs(sessions) -> None:
    queue = JobQueue(sessions)
    job_id = await queue.enqueue("x")
    async with sessions.begin() as session:
        (await session.get(Job, job_id)).status = "running"
    assert await queue.recover() == 1
    async with sessions() as session:
        statuses = (await session.scalars(select(Job.status))).all()
    assert statuses == ["queued"]


async def test_workers_process_queue(sessions) -> None:
    queue = JobQueue(sessions, concurrency=2, poll_interval_s=0.05)
    done = asyncio.Event()

    @queue.handler("ping")
    async def ping(payload):
        done.set()

    await queue.start()
    try:
        await queue.enqueue("ping")
        async with asyncio.timeout(2):
            await done.wait()
    finally:
        await queue.stop()


async def test_busy_counts_what_is_running_or_due(sessions) -> None:
    queue = JobQueue(sessions)
    await queue.enqueue("tidy", delay_s=3600)
    assert await queue.busy() == 0
    await queue.enqueue("work")
    assert await queue.busy() == 1
    assert await queue._claim()
    assert await queue.busy() == 1
