from __future__ import annotations

from datetime import timedelta

import pytest

from pr_reviewer import cleanup
from pr_reviewer.cleanup import Cleanup
from pr_reviewer.db.models import utcnow
from pr_reviewer.findings import Findings
from pr_reviewer.plugins.interfaces import PluginError
from pr_reviewer.reports import APP, EXPLORATION, Reports, artifact_key, publish
from pr_reviewer.web.report import ReportPage
from tests.conftest import REF, LocalForge

PAGE = {"route": "/", "changed": True, "new": False, "status": 200, "status_before": 200}


async def old_picture(plugins) -> str:
    name = await publish(plugins.store, b"png")
    plugins.store.stored_at[artifact_key(name)] -= timedelta(days=2)
    return name


async def report(sessions, forge: LocalForge, plugins) -> list[str]:
    """A report with pictures, of which it returns the names."""
    before, after, step = [await old_picture(plugins) for _ in range(3)]
    app = {"configured": True, "running": True, "problem": None, "output": ""}
    app |= {"started_before": True, "pages": [{**PAGE, "before": before, "after": after}]}
    tried = {"title": "Open it", "detail": "Fine.", "result": "works", "picture": step}
    explored = {"summary": "It works.", "steps": [tried], "suggestions": []}
    pr = forge.pull_requests[REF]
    await Reports(sessions).put(pr, APP, app)
    await Reports(sessions).put(pr, EXPLORATION, explored)
    return [before, after, step]


def close(forge: LocalForge, *, is_open: bool = False) -> None:
    pr = forge.pull_requests[REF]
    forge.pull_requests[REF] = pr.model_copy(update={"is_open": is_open})


async def closed_for(sessions, days: int) -> None:
    await Findings(sessions).update_state(REF, closed_at=utcnow() - timedelta(days=days))


async def test_replaced_pictures_go(sessions, forge: LocalForge, plugins) -> None:
    replaced = await report(sessions, forge, plugins)
    shown = await report(sessions, forge, plugins)
    new = await publish(plugins.store, b"png")  # its report isn't written yet
    other = "logs/a.txt"
    await plugins.store.put(other, b"", "text/plain")
    plugins.store.stored_at[other] -= timedelta(days=99)
    assert await Cleanup(sessions, plugins).sweep() == len(replaced)
    assert set(plugins.store.objects) == {artifact_key(n) for n in (*shown, new)} | {other}


async def test_closed_for_long(sessions, forge: LocalForge, plugins) -> None:
    await report(sessions, forge, plugins)
    sweep = Cleanup(sessions, plugins).sweep
    close(forge)
    assert await sweep() == 0  # it was closed only now, as far as we know
    await closed_for(sessions, 29)
    assert await sweep() == 0
    await closed_for(sessions, 30)
    assert await sweep() == 3 and not plugins.store.objects
    page = await ReportPage(sessions, None).page(REF)  # type: ignore[arg-type]
    html = bytes(page.body).decode()
    assert html.count("The pictures were deleted") == 2
    assert "It works." in html and "/screenshots/" not in html


async def test_opened_again(sessions, forge: LocalForge, plugins) -> None:
    await report(sessions, forge, plugins)
    await closed_for(sessions, 99)
    assert await Cleanup(sessions, plugins).sweep() == 0
    assert (await Findings(sessions).state(REF)).closed_at is None


async def test_kept_while_the_forge_does_not_answer(
    sessions, forge: LocalForge, plugins, monkeypatch: pytest.MonkeyPatch
) -> None:
    await report(sessions, forge, plugins)
    await closed_for(sessions, 99)

    async def down(ref):
        raise PluginError("down")

    monkeypatch.setattr(forge, "get_pull_request", down)
    assert await Cleanup(sessions, plugins).sweep() == 0


async def test_runs_every_day(sessions, plugins, forge, monkeypatch) -> None:
    from sqlalchemy import select

    from pr_reviewer.db.models import Job
    from tests.test_fixes import App

    async def fails(self):
        raise RuntimeError

    monkeypatch.setattr(Cleanup, "sweep", fails)
    app = App(sessions, plugins)
    await app.queue.enqueue(cleanup.JOB, dedupe_key=cleanup.JOB, max_attempts=1)
    assert await app.queue.run_one() and not await app.queue.run_one()
    async with sessions() as session:
        [_, following] = await session.scalars(select(Job).order_by(Job.id))
    assert following.status == "queued"
    assert following.run_after > utcnow() + timedelta(hours=23)
