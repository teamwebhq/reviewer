"""The report of a pull request. Its address is posted on the pull request."""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.asked import Asked
from reviewbyrobot.commands import Commands
from reviewbyrobot.db.models import ReviewRow
from reviewbyrobot.domain import PullRequestRef
from reviewbyrobot.findings import DISMISSED, FIXED, OPEN, Findings
from reviewbyrobot.items import FINDING, IDEA, PROBLEM
from reviewbyrobot.plugins.interfaces import PluginError
from reviewbyrobot.reports import ABOUT, CHANGES, EXPLORATION, TOUR, WORKING, Reports
from reviewbyrobot.review_settings import ReviewSettingsStore
from reviewbyrobot.web.agent import as_markdown
from reviewbyrobot.web.readers import Readers
from reviewbyrobot.web.render import read_form, render

NOTHING_YET = {"title": "", "author": "", "url": "", "base_branch": ""}


class ReportPage:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        readers: Readers,
        commands: Commands,
        settings: ReviewSettingsStore,
    ) -> None:
        self._readers = readers
        self._commands = commands
        self._settings = settings
        self._sessions = sessions
        self._reports = Reports(sessions)
        self._findings = Findings(sessions)

    def router(self) -> APIRouter:
        router = APIRouter(include_in_schema=False)
        router.add_api_route("/report/{token}", self.show, methods=["GET"])
        router.add_api_route("/report/{token}/ask", self.ask, methods=["POST"])
        router.add_api_route("/report/{token}/agent/{sealed}.md", self.agent, methods=["GET"])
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
        enabled = await self._settings.enabled(ref.repo)
        base = self._readers.base_url(request)
        return await self.page(
            ref,
            token=token,
            may_ask=enabled and await self._readers.may_ask(request, ref.repo) is not None,
            for_agent=f"{base}/report/{token}/agent/{self._readers.agent_pass(request, token)}.md",
        )

    async def ask(self, token: str, request: Request) -> Response:
        """The buttons: have something fixed, or the app tried out again."""
        self._readers.require_same_origin(request)
        ref = await self._reports.find(token)
        if ref is None:
            raise HTTPException(404, "no such report")
        by = await self._readers.may_ask(request, ref.repo)
        if by is None or not await self._settings.enabled(ref.repo):
            raise HTTPException(403, "you can't ask for changes to this repository")
        form = await read_form(request)
        note = " ".join(form.get("note", [""])[0].split())
        names = re.findall(r"[FTI]\d+", form.get("items", [""])[0])
        again = form.get("do") == ["try"]
        problem = None
        if names or again:
            command = f"/reviewer {'try' if again else 'fix ' + ' '.join(names)} {note}".strip()
            asked = Asked(by=by, text=f"{command} (from the report)", note=note)
            if again:
                await self._commands.try_out(ref, asked)
            else:
                problem = await self._commands.pick(ref, asked, names)
            if not problem:
                await self._reports.log(ref, f"{by or 'Someone'} asked on this page: `{command}`")
        if "hx-request" not in request.headers:  # no scripts, so load the page again
            if problem:
                raise HTTPException(409, problem)
            return RedirectResponse(f"/report/{token}{'#tried' if again else ''}", 303)
        doing = "trying out the app again" if again else f"fixing {', '.join(names)}"
        done = f"On it: {doing}. I'll answer on the pull request when it's done."
        events = {"toast": {"text": problem or done, "bad": bool(problem)}, "refresh": None}
        return Response(status_code=204, headers={"HX-Trigger": json.dumps(events)})

    async def agent(self, token: str, sealed: str, request: Request, items: str = "") -> Response:
        ref = await self._reports.find(token)
        try:
            allowed = ref and await self._readers.agent_may_read(ref.repo, token, sealed)
        except PluginError as exc:
            return PlainTextResponse(f"Couldn't check your access: {exc}\n", 502)
        if not ref or not allowed:
            text = "This address doesn't work any more. Copy a new one from the report.\n"
            return PlainTextResponse(text, 403)
        about = (await self._reports.sections(ref)).get(ABOUT)
        text = as_markdown(
            ref,
            about.data if about else {},
            await self._commands.items(ref),
            re.findall(r"[FTI]\d+", items.upper()),
            self._readers.base_url(request),
        )
        headers = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}
        return PlainTextResponse(text, media_type="text/markdown", headers=headers)

    async def page(
        self, ref: PullRequestRef, *, token: str = "", may_ask: bool = False, for_agent: str = ""
    ) -> Response:
        sections = await self._reports.sections(ref)
        latest, cost = await self._reviews(ref)
        found = await self._findings.of(ref)
        named = await self._commands.items(ref)
        problems = iter([i for i in named if i.kind == PROBLEM])
        ideas = iter([i for i in named if i.kind == IDEA])
        explored = sections.get(EXPLORATION)
        steps = explored.data.get("steps", []) if explored else []
        suggestions = explored.data.get("suggestions", []) if explored else []
        fixing = await self._commands.being_fixed(ref)
        # The first review is among what the report still waits for, see `doing`.
        again = latest is not None and await self._commands.being_reviewed(ref)
        about = sections.get(ABOUT)
        newer = about.head_sha if about and latest and about.head_sha != latest.head_sha else None
        order = {OPEN: 0, FIXED: 1, DISMISSED: 2}
        found.sort(key=lambda f: (order.get(f.status, 3), -f.severity))

        files: list[dict[str, Any]] = []
        if CHANGES in sections:
            files = sections[CHANGES].data["files"]
        hunks = {h["id"]: {**h, "path": f["path"]} for f in files for h in f["hunks"]}
        tour = sections.get(TOUR)
        doing = [
            words
            for words, busy in (
                ("reviewing the code", latest is None),
                ("writing the explanation", tour is not None and tour.state == WORKING),
                ("trying out the app", explored is not None and explored.state == WORKING),
            )
            if busy
        ]
        told = {h for step in tour.data.get("steps", []) for h in step["hunks"]} if tour else set()
        response = render(
            "report.html",
            ref=ref,
            about=about.data if about else NOTHING_YET,
            sections=sections,
            token=token,
            may_ask=may_ask,
            for_agent=for_agent,
            fixing=fixing,
            names={i.row.id: i for i in named if i.kind == FINDING and i.row},
            steps=[(s, None if s["result"] == "works" else next(problems)) for s in steps],
            ideas=[(s, next(ideas)) for s in suggestions],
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
            # Something to read besides the log: until then the sections would all be empty.
            ready=latest is not None
            or any(s.state != WORKING for n, s in sections.items() if n not in (ABOUT, CHANGES)),
            doing=" and ".join(", ".join(doing).rsplit(", ", 1)),
            again=again,
            newer=newer,
            working=bool(fixing or doing or again),
        )
        response.headers["X-Robots-Tag"] = "noindex"
        response.headers["Cache-Control"] = "private, no-store"
        return response
