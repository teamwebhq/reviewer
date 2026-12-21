"""What was found on each pull request, and what became of it."""

from __future__ import annotations

from sqlalchemy import exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_reviewer.db.models import FindingRow, ReviewRow
from pr_reviewer.domain import (
    CheckState,
    CheckStatus,
    PullRequest,
    PullRequestRef,
    RepoRef,
    ThreadRef,
)

OPEN, DISMISSED, FIXED = "open", "dismissed", "fixed"
MAX_LESSONS = 30


def _same_repo(repo: RepoRef) -> tuple:  # type: ignore[type-arg]
    return ReviewRow.forge == repo.forge, ReviewRow.repo == repo.full_name


def _same_pr(ref: PullRequestRef) -> tuple:  # type: ignore[type-arg]
    return *_same_repo(ref.repo), ReviewRow.number == ref.number


class Findings:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def of(self, ref: PullRequestRef) -> list[FindingRow]:
        async with self._sessions() as session:
            query = select(FindingRow).join(ReviewRow).where(*_same_pr(ref))
            return list(await session.scalars(query.order_by(FindingRow.created_at)))

    async def in_thread(self, thread: ThreadRef) -> FindingRow | None:
        async with self._sessions() as session:
            query = select(FindingRow).join(ReviewRow).where(*_same_pr(thread.pr))
            return await session.scalar(query.where(FindingRow.thread_id == thread.id))

    async def dismissed_elsewhere(self, ref: PullRequestRef) -> list[FindingRow]:
        """The latest findings dismissed with a reason on the repository's other pull requests."""
        async with self._sessions() as session:
            query = (
                select(FindingRow)
                .join(ReviewRow)
                .where(
                    *_same_repo(ref.repo),
                    ReviewRow.number != ref.number,
                    FindingRow.status == DISMISSED,
                    FindingRow.dismissed_because != "",
                )
                .order_by(FindingRow.created_at.desc())
                .limit(MAX_LESSONS)
            )
            return list(await session.scalars(query))

    async def _set(self, finding: FindingRow, **values: str | None) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(FindingRow).where(FindingRow.id == finding.id).values(**values)
            )

    async def dismiss(self, finding: FindingRow, because: str) -> None:
        await self._set(finding, status=DISMISSED, dismissed_because=because, fixed_in=None)

    async def mark_fixed(self, finding: FindingRow, sha: str) -> None:
        await self._set(finding, status=FIXED, fixed_in=sha, dismissed_because=None)

    async def covers(self, pr: PullRequest) -> bool:
        """Whether the head has been reviewed, or is one of our own fixes on top of that."""
        async with self._sessions() as session:
            query = select(ReviewRow.id).where(
                *_same_pr(pr.ref),
                or_(
                    ReviewRow.head_sha == pr.head_sha,
                    exists().where(
                        FindingRow.review_id == ReviewRow.id, FindingRow.fixed_in == pr.head_sha
                    ),
                ),
            )
            return await session.scalar(query.limit(1)) is not None

    async def check_status(self, ref: PullRequestRef, summary: str = "") -> CheckStatus:
        found = await self.of(ref)
        still_open = [f for f in found if f.status == OPEN]
        if not still_open:
            title = "No open findings" if found else "No problems"
            return CheckStatus(state=CheckState.SUCCESS, title=title, summary=summary)
        listed = "\n".join(f"- `{f.file}:{f.line}` {f.title}" for f in still_open)
        count = len(still_open)
        return CheckStatus(
            state=CheckState.NEUTRAL,
            title=f"{count} open finding{'' if count == 1 else 's'}",
            summary=f"{summary}\n\n{listed}".strip(),
        )
