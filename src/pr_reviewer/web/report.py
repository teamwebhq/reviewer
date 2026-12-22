"""The report of a pull request. Its address is posted on the pull request."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_reviewer.db.models import ReviewRow
from pr_reviewer.domain import PullRequestRef
from pr_reviewer.findings import DISMISSED, FIXED, OPEN, Findings
from pr_reviewer.reports import ABOUT, CHANGES, TOUR, WORKING, Reports
from pr_reviewer.web.readers import Readers
from pr_reviewer.web.render import render

NOTHING_YET = {"title": "", "author": "", "url": "", "base_branch": ""}


class ReportPage:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], readers: Readers) -> None:
        self._readers = readers
        self._sessions = sessions
        self._reports = Reports(sessions)
        self._findings = Findings(sessions)

    def router(self) -> APIRouter:
        router = APIRouter(include_in_schema=False)
        router.add_api_route("/report/{token}", self.show, methods=["GET"])
        return router

    async def _reviews(self, ref: PullRequestRef) -> tuple[ReviewRow | None, float]:
        """The latest review, and what all of them cost."""
        same = (
            ReviewRow.forge == ref.repo.forge,
            ReviewRow.repo == ref.repo.full_name,
            ReviewRow.number == ref.number,
        )
        async with self._sessions() as session:
            query = select(ReviewRow).where(*same).order_by(ReviewRow.id.desc()).limit(1)
            latest = await session.scalar(query)
            cost = await session.scalar(select(func.sum(ReviewRow.cost_usd)).where(*same))
        return latest, cost or 0.0

    async def show(self, token: str, request: Request) -> Response:
        ref = await self._reports.find(token)
        if ref is None:
            raise HTTPException(404, "no such report")
        if refusal := await self._readers.refuse(request, ref.repo, token):
            return refusal
        return await self.page(ref)

    async def page(self, ref: PullRequestRef) -> Response:
        sections = await self._reports.sections(ref)
        latest, cost = await self._reviews(ref)
        found = await self._findings.of(ref)
        order = {OPEN: 0, FIXED: 1, DISMISSED: 2}
        found.sort(key=lambda f: (order.get(f.status, 3), -f.severity))

        files: list[dict[str, Any]] = []
        if CHANGES in sections:
            files = sections[CHANGES].data["files"]
        hunks = {h["id"]: {**h, "path": f["path"]} for f in files for h in f["hunks"]}
        tour = sections.get(TOUR)
        told = {h for step in tour.data.get("steps", []) for h in step["hunks"]} if tour else set()
        response = render(
            "report.html",
            ref=ref,
            about=sections[ABOUT].data if ABOUT in sections else NOTHING_YET,
            sections=sections,
            latest=latest,
            findings=found,
            open_count=sum(f.status == OPEN for f in found),
            hunks=hunks,
            untold=[
                {**f, "hunks": [h for h in f["hunks"] if h["id"] not in told]}
                for f in files
                if not f["hunks"] or any(h["id"] not in told for h in f["hunks"])
            ],
            activity=await self._reports.activity(ref),
            cost=cost + sum(s.cost_usd or 0 for s in sections.values()),
            working=any(s.state == WORKING for s in sections.values()),
        )
        response.headers["X-Robots-Tag"] = "noindex"
        response.headers["Cache-Control"] = "private, no-store"
        return response
