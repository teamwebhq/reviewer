"""What was found on each pull request, and what became of it."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from sqlalchemy import select, true, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.db.models import FindingRow, PullRequestRow, ReportLinkRow, ReviewRow, utcnow
from reviewbyrobot.domain import (
    CheckState,
    CheckStatus,
    PullRequest,
    PullRequestRef,
    RepoRef,
    ThreadRef,
)
from reviewbyrobot.plugins.interfaces import Forge

OPEN, DISMISSED, FIXED = "open", "dismissed", "fixed"
REQUEST = "request"  # the origin of what someone asked for in their own words
MAX_LESSONS = 30


def _same_repo(repo: RepoRef) -> tuple:  # type: ignore[type-arg]
    return ReviewRow.forge == repo.forge, ReviewRow.repo == repo.full_name


def _same_pr(ref: PullRequestRef) -> tuple:  # type: ignore[type-arg]
    return *_same_repo(ref.repo), ReviewRow.number == ref.number


class Findings:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def of(self, ref: PullRequestRef) -> list[FindingRow]:
        """The findings, in the order in which they were found."""
        return [row for row in await self._all(ref) if row.origin is None]

    async def asked_for(self, ref: PullRequestRef) -> list[FindingRow]:
        """What people had us fix that no review had found."""
        return [row for row in await self._all(ref) if row.origin is not None]

    async def _all(self, ref: PullRequestRef) -> list[FindingRow]:
        async with self._sessions() as session:
            query = select(FindingRow).join(ReviewRow).where(*_same_pr(ref))
            query = query.order_by(FindingRow.created_at, FindingRow.id)
            return list(await session.scalars(query))

    async def ask_for(
        self, ref: PullRequestRef, *, origin: str, category: str, title: str, body: str
    ) -> str | None:
        """Keep something that isn't a finding like one, so that it can be fixed. Returns its id,
        or None if the pull request has had no review to add it to."""
        async with self._sessions.begin() as session:
            latest = select(ReviewRow.id).where(*_same_pr(ref)).order_by(ReviewRow.id.desc())
            review_id = await session.scalar(latest.limit(1))
            if review_id is None:
                return None
            row = FindingRow(
                id=uuid4().hex,
                review_id=review_id,
                origin=origin,
                category=category,
                title=title,
                body=body,
                file="",
                line=0,
                severity=0,
                confidence=100,
                created_at=utcnow(),
            )
            session.add(row)
            return row.id

    async def in_thread(self, thread: ThreadRef) -> FindingRow | None:
        async with self._sessions() as session:
            query = select(FindingRow).join(ReviewRow).where(*_same_pr(thread.pr))
            return await session.scalar(query.where(FindingRow.thread_id == thread.id))

    async def lessons(
        self, repo: RepoRef, *, besides: int | None = None
    ) -> list[tuple[FindingRow, int]]:
        """What reviews of a repository take into account: the latest findings that people
        dismissed with a reason, and the pull requests they were on."""
        async with self._sessions() as session:
            query = (
                select(FindingRow, ReviewRow.number)
                .join(ReviewRow)
                .where(
                    *_same_repo(repo),
                    ReviewRow.number != besides if besides is not None else true(),
                    FindingRow.status == DISMISSED,
                    FindingRow.dismissed_because != "",
                )
                .order_by(FindingRow.created_at.desc())
                .limit(MAX_LESSONS)
            )
            return [(finding, number) for finding, number in await session.execute(query)]

    async def forget(self, repo: RepoRef, finding_id: str) -> None:
        """Drop the reason, so that it isn't applied any more. The finding stays dismissed."""
        async with self._sessions.begin() as session:
            of_repo = select(ReviewRow.id).where(*_same_repo(repo))
            await session.execute(
                update(FindingRow)
                .where(FindingRow.id == finding_id, FindingRow.review_id.in_(of_repo))
                .values(dismissed_because=None)
            )

    async def state(self, ref: PullRequestRef) -> PullRequestRow:
        key = (ref.repo.forge, ref.repo.full_name, ref.number)
        async with self._sessions() as session:
            row = await session.get(PullRequestRow, key)
        return row or PullRequestRow(
            forge=key[0], repo=key[1], number=key[2], automatic_fixes=0, own_rounds=0
        )

    async def update_state(self, ref: PullRequestRef, **values: Any) -> None:
        row = await self.state(ref)
        for name, value in values.items():
            setattr(row, name, value)
        async with self._sessions.begin() as session:
            await session.merge(row)

    async def pushed(
        self, forge: Forge, pr: PullRequest, sha: str, *, unprompted: bool = False
    ) -> None:
        """We pushed `sha` on top of `pr`. The forge's event about that leads to its review, which
        only has to look at our own work if the rest was reviewed."""
        rounds = (await self.state(pr.ref)).own_rounds + 1 if unprompted else 0
        await self.update_state(pr.ref, own_rounds=rounds)
        if await self.last_reviewed(pr):
            await self.update_state(pr.ref, covered_head=sha)
            head = pr.model_copy(update={"head_sha": sha})
            status = CheckStatus(state=CheckState.PENDING, title="My own changes need a review")
            await forge.set_status(head, status)

    async def _set(self, finding: FindingRow, **values: Any) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(FindingRow).where(FindingRow.id == finding.id).values(**values)
            )

    async def dismiss(self, finding: FindingRow, because: str) -> None:
        await self._set(finding, status=DISMISSED, dismissed_because=because, fixed_in=None)

    async def mark_fixed(self, finding: FindingRow, sha: str) -> None:
        await self._set(finding, status=FIXED, fixed_in=sha, dismissed_because=None)

    async def settle_promise(self, finding: FindingRow) -> None:
        await self._set(finding, promised=False)

    async def on_own_work(self, finding: FindingRow) -> bool:
        async with self._sessions() as session:
            review = await session.get(ReviewRow, finding.review_id)
        return review is not None and review.own_work

    async def last_reviewed(self, pr: PullRequest) -> str | None:
        """The commit up to which everything was reviewed: the head itself, or an earlier one if
        only our own work came after it. None if other changes still need a review."""
        async with self._sessions() as session:
            reviewed = select(ReviewRow.head_sha).where(*_same_pr(pr.ref))
            if await session.scalar(reviewed.where(ReviewRow.head_sha == pr.head_sha).limit(1)):
                return pr.head_sha
            if (await self.state(pr.ref)).covered_head != pr.head_sha:
                return None
            return await session.scalar(reviewed.order_by(ReviewRow.id.desc()).limit(1))

    async def check_status(self, ref: PullRequestRef, summary: str = "") -> CheckStatus:
        found = await self.of(ref)
        async with self._sessions() as session:
            key = (ref.repo.forge, ref.repo.full_name, ref.number)
            link = await session.get(ReportLinkRow, key)
        url = link.url if link else None
        still_open = [f for f in found if f.status == OPEN]
        if not still_open:
            title = "No open findings" if found else "No problems"
            return CheckStatus(
                state=CheckState.SUCCESS, title=title, summary=summary, details_url=url
            )
        listed = "\n".join(f"- `{f.file}:{f.line}` {f.title}" for f in still_open)
        count = len(still_open)
        return CheckStatus(
            state=CheckState.NEUTRAL,
            title=f"{count} open finding{'' if count == 1 else 's'}",
            summary=f"{summary}\n\n{listed}".strip(),
            details_url=url,
        )
