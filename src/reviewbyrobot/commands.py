"""What people ask for by name: `/reviewer …` comments, and the buttons on the report."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.asked import Asked
from reviewbyrobot.db.models import Job
from reviewbyrobot.domain import Permission, PullRequestRef
from reviewbyrobot.events import CommandIssued
from reviewbyrobot.explain import Explainer
from reviewbyrobot.findings import FIXED, OPEN, REQUEST, Findings
from reviewbyrobot.items import FINDING, Item, items, parse
from reviewbyrobot.jobs import JobQueue
from reviewbyrobot.onboarding import Onboarding
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.reports import EXPLORATION, Reports

MAX_TITLE = 80
HELP = """\
- `/reviewer fix` fixes the open findings
- `/reviewer fix T1 I2` fixes what has these names on the report, and `/reviewer fix problems` \
what went wrong when I tried out the app
- `/reviewer fix [what to do]` does what you write
- `/reviewer try [what to look at]` tries out the app again
- `/reviewer review` reviews the pull request again
- `/reviewer resolve [how]` resolves merge conflicts
- `/reviewer init` writes a `.reviewer.yml`"""


def pr_key(pr: PullRequestRef) -> str:
    return f"{pr.repo.forge}:{pr.repo.full_name}#{pr.number}"


def may_ask(permission: Permission) -> bool:
    return permission in (Permission.WRITE, Permission.ADMIN)


class Commands:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        plugins: Plugins,
        queue: JobQueue,
        explainer: Explainer,
        onboarding: Onboarding,
    ) -> None:
        self._sessions = sessions
        self._plugins = plugins
        self._queue = queue
        self._explainer = explainer
        self._onboarding = onboarding
        self._findings = Findings(sessions)
        self._reports = Reports(sessions)

    async def handle(self, event: CommandIssued) -> None:
        ref, forge = event.pr, self._plugins.forge
        if not may_ask(await forge.permission(ref.repo, event.author)):
            return
        if event.comment:
            await forge.acknowledge(event.comment)
        text = f"/reviewer {event.command} {event.args}".strip()
        asked = Asked(by=event.author, text=text, comment=event.comment)
        match event.command:
            case "review":
                await self.review(ref, force=True)
            case "fix":
                if problem := await self._fix(ref, asked, event.args):
                    await asked.answer(forge, ref, problem)
            case "try":
                await self.try_out(ref, asked.model_copy(update={"note": event.args}))
            case "resolve":
                await self.resolve(ref, asked=True, hint=event.args)
            case "init":
                await self._onboarding.begin(ref.repo, ref)
            case _:
                first = "" if event.command == "help" else "I don't know that command. "
                await asked.answer(forge, ref, f"{first}This is what I can do:\n\n{HELP}")

    async def review(self, ref: PullRequestRef, *, force: bool) -> None:
        key = pr_key(ref)
        await self._queue.enqueue(
            "review",
            {"pr": ref.model_dump(mode="json"), "force": force},
            concurrency_key=key,
            dedupe_key=f"review:{key}:{force}",
        )

    async def resolve(self, ref: PullRequestRef, *, delay_s: float = 0, **asked: Any) -> None:
        key = pr_key(ref)
        await self._queue.enqueue(
            "conflicts",
            {"pr": ref.model_dump(mode="json"), **asked},
            concurrency_key=key,
            dedupe_key=None if asked else f"conflicts:{key}",
            delay_s=delay_s,
        )

    async def items(self, ref: PullRequestRef) -> list[Item]:
        explored = (await self._reports.sections(ref)).get(EXPLORATION)
        return items(await self._findings.of(ref), explored, await self._findings.asked_for(ref))

    async def _fix(self, ref: PullRequestRef, asked: Asked, args: str) -> str | None:
        """Returns why nothing was started, if so."""
        wanted = parse(args)
        asked = asked.model_copy(update={"note": wanted.note})
        if wanted.task:
            title = wanted.task.splitlines()[0]
            title = title if len(title) <= MAX_TITLE else f"{title[: MAX_TITLE - 1]}…"
            new = await self._findings.ask_for(
                ref, origin=REQUEST, category=REQUEST, title=title, body=wanted.task
            )
            return await self._start(ref, asked, [new])
        if wanted.kinds == (FINDING,):
            await self.fix(ref, asked, None)
            return None
        there = await self.items(ref)
        names = wanted.names or [
            i.name for i in there if i.kind in wanted.kinds and i.status == OPEN
        ]
        return await self.pick(ref, asked, list(names), there)

    async def pick(
        self, ref: PullRequestRef, asked: Asked, names: list[str], there: list[Item] | None = None
    ) -> str | None:
        """Fix what has these names on the report. Returns why nothing was started, if so."""
        if there is None:
            there = await self.items(ref)
        known = {item.name: item for item in there}
        if unknown := [name for name in names if name not in known]:
            text = f"There is no {' or '.join(unknown)} on the report"
            running = (await self._reports.sections(ref)).get(EXPLORATION)
            if running and running.state == "working":
                text += " yet. I'm still trying out the app"
            return f"{text}. So I haven't started on anything."
        if not names:
            return "The report has nothing open of that kind."
        ids = []
        for item in [known[name] for name in names]:
            if item.row:
                ids.append(item.row.id)
                continue
            assert item.origin
            body = item.detail + (f"\n\nPage: {item.where}" if item.where else "")
            new = await self._findings.ask_for(
                ref, origin=item.origin, category=item.kind, title=item.title, body=body
            )
            ids.append(new)
        return await self._start(ref, asked, ids)

    async def _start(self, ref: PullRequestRef, asked: Asked, ids: list[str | None]) -> str | None:
        there = [i for i in ids if i]
        if len(there) < len(ids):
            return "I have to review this pull request first. `/reviewer review` does that."
        await self.fix(ref, asked, there)
        return None

    async def fix(self, ref: PullRequestRef, asked: Asked | None, ids: list[str] | None) -> None:
        payload = {
            "pr": ref.model_dump(mode="json"),
            "ids": ids,
            "asked": asked.model_dump(mode="json") if asked else None,
        }
        await self._queue.enqueue("fix", payload, concurrency_key=pr_key(ref))

    async def explain(self, ref: PullRequestRef) -> bool:
        """Queue the longer look at it. Returns whether there is one to come."""
        if not await self._explainer.announce(ref):
            return False
        key = f"explain:{pr_key(ref)}"
        payload = {"pr": ref.model_dump(mode="json")}
        # Under its own key: replies and fixes shouldn't have to wait for this.
        await self._queue.enqueue(
            "explain", payload, concurrency_key=key, dedupe_key=key, max_attempts=1
        )
        return True

    async def try_out(self, ref: PullRequestRef, asked: Asked) -> None:
        there = await self.items(ref)
        before = "\n".join(
            f"- {i.title} ({'should be solved now' if i.status == FIXED else 'was not worked on'})"
            for i in there
            if i.kind != FINDING
        )
        await self._explainer.announce_again(ref)
        payload = {
            "pr": ref.model_dump(mode="json"),
            "asked": asked.model_dump(mode="json"),
            "before": before,
        }
        key = f"explain:{pr_key(ref)}"
        await self._queue.enqueue("try", payload, concurrency_key=key, max_attempts=1)

    async def _unfinished(self, ref: PullRequestRef, kind: str) -> list[dict[str, Any]]:
        """The payloads of the jobs of this kind that run, or wait for their turn."""
        async with self._sessions() as session:
            query = select(Job.payload).where(
                Job.kind == kind,
                Job.concurrency_key == pr_key(ref),
                Job.status.in_(["queued", "running"]),
            )
            return list(await session.scalars(query))

    async def being_reviewed(self, ref: PullRequestRef) -> bool:
        return bool(await self._unfinished(ref, "review"))

    async def being_fixed(self, ref: PullRequestRef) -> list[str]:
        """The titles of what is being fixed, or waits for that."""
        jobs = await self._unfinished(ref, "fix")
        if not jobs:
            return []
        found = await self._findings.of(ref)
        rows = found + await self._findings.asked_for(ref)
        still_open = {f.id for f in found if f.status == OPEN}
        ids = {i for job in jobs for i in (still_open if job["ids"] is None else job["ids"])}
        return [row.title for row in rows if row.id in ids]
