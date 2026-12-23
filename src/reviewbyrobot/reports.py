"""What a pull request's report page is made of: sections, a log, and the page's address."""

from __future__ import annotations

import secrets
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.db.models import ActivityRow, ReportLinkRow, ReportSectionRow, utcnow
from reviewbyrobot.domain import PullRequest, PullRequestRef, RepoRef
from reviewbyrobot.plugins.interfaces import ArtifactStore

WORKING, DONE, FAILED, SKIPPED = "working", "done", "failed", "skipped"
# The sections, by who writes them: the review, and the longer work after it.
ABOUT, APP, STRUCTURE = "about", "app", "structure"
CHANGES, TOUR, EXPLORATION = "changes", "tour", "exploration"


PICTURES = "screenshots/"


def artifact_key(picture: str) -> str:
    return f"{PICTURES}{picture}.png"


async def publish(store: ArtifactStore, png: bytes) -> str:
    """Store a picture. Returns its name, which nobody can guess."""
    picture = uuid4().hex
    await store.put(artifact_key(picture), png, "image/png")
    return picture


def _key(ref: PullRequestRef) -> dict[str, Any]:
    return {"forge": ref.repo.forge, "repo": ref.repo.full_name, "number": ref.number}


class Reports:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def link(self, ref: PullRequestRef, public_url: str) -> str:
        """The page's address, which stays the same for as long as the pull request exists."""
        async with self._sessions.begin() as session:
            row = await session.get(ReportLinkRow, tuple(_key(ref).values()))
            token = row.token if row else secrets.token_urlsafe(24)
            url = f"{public_url.rstrip('/')}/report/{token}"
            await session.merge(ReportLinkRow(**_key(ref), token=token, url=url))
        return url

    async def url(self, ref: PullRequestRef) -> str | None:
        async with self._sessions() as session:
            row = await session.get(ReportLinkRow, tuple(_key(ref).values()))
        return row.url if row else None

    async def find(self, token: str) -> PullRequestRef | None:
        async with self._sessions() as session:
            row = await session.scalar(select(ReportLinkRow).where(ReportLinkRow.token == token))
        if row is None:
            return None
        owner, _, name = row.repo.rpartition("/")
        repo = RepoRef(forge=row.forge, owner=owner, name=name)
        return PullRequestRef(repo=repo, number=row.number)

    async def put(
        self,
        pr: PullRequest,
        name: str,
        data: dict[str, Any] | None = None,
        *,
        state: str = DONE,
        cost_usd: float | None = None,
    ) -> None:
        async with self._sessions.begin() as session:
            await session.merge(
                ReportSectionRow(
                    **_key(pr.ref),
                    name=name,
                    head_sha=pr.head_sha,
                    state=state,
                    data=data or {},
                    cost_usd=cost_usd,
                    updated_at=utcnow(),
                )
            )

    async def introduce(self, pr: PullRequest) -> None:
        """What the page says about the pull request itself, as of the commit being reviewed. Until
        that review is finished, this is how the page knows that the last one is out of date."""
        about = {
            "title": pr.title,
            "author": pr.author,
            "url": pr.url,
            "base_branch": pr.base_branch,
            "head_branch": pr.head_branch,
        }
        await self.put(pr, ABOUT, about)

    async def sections(self, ref: PullRequestRef) -> dict[str, ReportSectionRow]:
        async with self._sessions() as session:
            query = select(ReportSectionRow).filter_by(**_key(ref))
            return {row.name: row for row in await session.scalars(query)}

    async def log(self, ref: PullRequestRef, text: str) -> None:
        async with self._sessions.begin() as session:
            session.add(ActivityRow(**_key(ref), text=text, at=utcnow()))

    async def activity(self, ref: PullRequestRef) -> list[ActivityRow]:
        async with self._sessions() as session:
            query = select(ActivityRow).filter_by(**_key(ref)).order_by(ActivityRow.id)
            return list(await session.scalars(query))
