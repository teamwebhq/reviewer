"""The settings pages: which repositories to review, how, and with which skills."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import UploadFile

from reviewbyrobot.db.models import ReviewRow, utcnow
from reviewbyrobot.domain import RepoInfo, RepoRef
from reviewbyrobot.environment import Environments
from reviewbyrobot.findings import Findings
from reviewbyrobot.fixes import MAX_ROUNDS
from reviewbyrobot.onboarding import Onboarding
from reviewbyrobot.plugin_settings import PluginSettings, SettingsError
from reviewbyrobot.plugins.interfaces import Forge, PluginError
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.review_settings import (
    AUTOFIX,
    DEFAULTS,
    KINDS,
    PICKINESS,
    InvalidSettings,
    Policy,
    ReviewSettings,
    ReviewSettingsStore,
    parse_skill,
    resolve,
    settings_from_form,
)
from reviewbyrobot.skill_upload import MAX_UPLOAD_BYTES, read_skills
from reviewbyrobot.variables import InvalidVariables, Variables
from reviewbyrobot.web.auth import Auth
from reviewbyrobot.web.render import read_form, render

log = logging.getLogger(__name__)
REPOS_CACHE_S = 60


def ago(then: datetime) -> str:
    minutes = int((utcnow() - then).total_seconds() // 60)
    for size, unit in ((1440, "day"), (60, "hour"), (1, "minute")):
        if count := minutes // size:
            return f"{count} {unit}{'' if count == 1 else 's'} ago"
    return "just now"


def describe(policy: Policy) -> str:
    parts = [
        PICKINESS[policy.pickiness].label,
        ", ".join(KINDS[k].label.lower() for k in policy.kinds) or "only your instructions",
    ]
    if policy.skills:
        parts.append(f"{len(policy.skills)} skill{'' if len(policy.skills) == 1 else 's'}")
    return " · ".join(parts)


def customized(settings: ReviewSettings) -> bool:
    return settings.model_copy(update={"enabled": False}) != ReviewSettings()


class SettingsPages:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        plugins: Plugins,
        store: ReviewSettingsStore,
        auth: Auth,
        saved: PluginSettings,
    ) -> None:
        self._variables = Variables(saved)
        self._sessions = sessions
        self._plugins = plugins
        self._store = store
        self._findings = Findings(sessions)
        self._environments = Environments(sessions, plugins)
        self._onboarding = Onboarding(sessions, plugins)
        self._auth = auth
        self._repos: tuple[Forge, float, list[RepoInfo]] | None = None

    def router(self) -> APIRouter:
        router = APIRouter(include_in_schema=False)
        for path, method, handler in (
            ("/", "GET", self.index),
            ("/repos/{full_name:path}", "GET", self.repo),
            ("/repos/{full_name:path}", "POST", self.save_repo),
            ("/defaults", "GET", self.defaults),
            ("/defaults", "POST", self.save_defaults),
            ("/skills", "GET", self.skills),
            ("/skills", "POST", self.create_skill),
            ("/skills/new", "GET", self.new_skill),
            ("/skills/upload", "POST", self.upload_skills),
            ("/skills/{name}", "GET", self.skill),
            ("/skills/{name}", "POST", self.save_skill),
            ("/skills/{name}/delete", "POST", self.delete_skill),
        ):
            router.add_api_route(path, handler, methods=[method])
        return router

    # --- Repositories --------------------------------------------------------------------

    async def _list_repos(self, *, refresh: bool = False) -> list[RepoInfo]:
        """The forge's list, kept for a minute: a large organization takes several requests."""
        forge = self._plugins.forge
        if self._repos and not refresh:
            of, at, repos = self._repos
            if of is forge and time.monotonic() - at < REPOS_CACHE_S:
                return repos
        repos = sorted(await forge.list_repos(), key=lambda r: r.ref.full_name.lower())
        self._repos = (forge, time.monotonic(), repos)
        return repos

    def _repo_ref(self, full_name: str) -> RepoRef:
        owner, _, name = full_name.rpartition("/")
        if not owner or not name:
            raise HTTPException(404, "no such repository")
        return RepoRef(forge=self._plugins.forge.name, owner=owner, name=name)

    async def _known_repo(self, full_name: str) -> RepoRef:
        """A repository that may be configured: one that the reviewer has access to."""
        wanted = self._repo_ref(full_name)
        for refresh in (False, True):
            for info in await self._list_repos(refresh=refresh):
                if self._store.scope(info.ref) == self._store.scope(wanted):
                    return info.ref
        raise HTTPException(404, "the reviewer has no access to that repository")

    async def _last_reviews(self) -> dict[str, ReviewRow]:
        async with self._sessions() as session:
            latest = select(func.max(ReviewRow.id)).group_by(ReviewRow.forge, ReviewRow.repo)
            rows = await session.scalars(select(ReviewRow).where(ReviewRow.id.in_(latest)))
            return {f"{row.forge}:{row.repo.lower()}": row for row in rows}

    async def index(self, request: Request) -> Response:
        self._auth.require(request)
        query = request.query_params.get("q", "").strip()
        problem, repos = "", []
        try:
            repos = await self._list_repos(refresh="refresh" in request.query_params)
        except PluginError as exc:
            log.warning("could not list repositories: %s", exc)
            problem = str(exc)
        settings, skills = await self._store.all(), await self._store.skills()
        defaults, reviews = await self._store.get(DEFAULTS), await self._last_reviews()
        on: list[dict[str, Any]] = []
        off: list[dict[str, Any]] = []
        for info in repos:
            if query.lower() not in info.ref.full_name.lower():
                continue
            scope = self._store.scope(info.ref)
            own = settings.get(scope, ReviewSettings())
            last = reviews.get(scope)
            (on if own.enabled else off).append(
                {
                    "name": info.ref.full_name,
                    "url": self._repo_url(info.ref),
                    "private": info.private,
                    "customized": customized(own),
                    "summary": describe(resolve(defaults, own, skills)),
                    "last": f"#{last.number}, {ago(last.created_at)}" if last else "",
                }
            )
        install = next((s for s in self._plugins.forge.setup_steps() if s.install_url), None)
        return render(
            "repos.html",
            on=on,
            off=off,
            total=len(repos),
            query=query,
            problem=problem,
            install=install,
        )

    @staticmethod
    def _repo_url(repo: RepoRef) -> str:
        return f"/repos/{quote(repo.full_name)}"

    async def repo(self, full_name: str, request: Request) -> Response:
        self._auth.require(request)
        try:
            repo = await self._known_repo(full_name)
        except PluginError as exc:
            return render("problem.html", status=502, message=str(exc), back="/")
        return await self._repo_page(repo, request)

    async def _repo_page(
        self, repo: RepoRef, request: Request, own: ReviewSettings | None = None, error: str = ""
    ) -> Response:
        return await self._settings_page(
            title=repo.full_name,
            own=own or await self._store.get(self._store.scope(repo)),
            action=self._repo_url(repo),
            is_repo=True,
            learned=await self._findings.lessons(repo),
            app=await self._environments.row(repo),
            at=datetime.fromisoformat,
            variables=await self._variables.saved(repo),
            ago=ago,
            saved="saved" in request.query_params,
            error=error,
        )

    async def _settings_page(self, *, own: ReviewSettings, error: str, **context: Any) -> Response:
        return render(
            "settings.html",
            status=400 if error else 200,
            own=own,
            defaults=await self._store.get(DEFAULTS),
            skills=await self._store.skills(),
            all_kinds=KINDS,
            all_pickiness=PICKINESS,
            all_autofix=AUTOFIX,
            max_rounds=MAX_ROUNDS,
            error=error,
            **context,
        )

    async def _check(self, defaults: ReviewSettings, own: ReviewSettings) -> None:
        policy = resolve(defaults, own, await self._store.skills())
        if not (policy.kinds or policy.instructions or policy.skills):
            raise InvalidSettings("Choose at least one thing to look for, or write instructions.")

    async def save_repo(self, full_name: str, request: Request) -> Response:
        self._auth.require(request)
        form = await read_form(request)
        try:
            repo = await self._known_repo(full_name)
        except PluginError as exc:
            return render("problem.html", status=502, message=str(exc), back="/")
        if "switch" in form:
            await self._store.set_enabled(repo, form["switch"][0] == "on")
            if "stay" in form:  # from its own page
                return RedirectResponse(self._repo_url(repo), 303)
            query = form.get("q", [""])[0]
            return RedirectResponse(f"/?{urlencode({'q': query})}" if query else "/", 303)
        if "forget" in form:
            await self._findings.forget(repo, form["forget"][0])
            return RedirectResponse(f"{self._repo_url(repo)}#learned", 303)
        if "build_again" in form:
            await self._environments.build_again(repo)
            return RedirectResponse(f"{self._repo_url(repo)}#app", 303)
        if "init" in form:
            await self._onboarding.begin(repo)
            return RedirectResponse(f"{self._repo_url(repo)}#app", 303)
        if "stop_init" in form:
            await self._onboarding.stop(repo)
            return RedirectResponse(f"{self._repo_url(repo)}#app", 303)
        if "remove_variable" in form:
            await self._variables.remove(repo, form["remove_variable"][0])
            return RedirectResponse(f"{self._repo_url(repo)}#variables", 303)
        if "add_variables" in form:
            try:
                await self._variables.add(repo, form.get("variables", [""])[0])
            except (InvalidVariables, SettingsError) as exc:
                return await self._repo_page(repo, request, error=str(exc))
            return RedirectResponse(f"{self._repo_url(repo)}#variables", 303)
        own: ReviewSettings | None = None
        try:
            own = settings_from_form(form, enabled="enabled" in form)
            await self._check(await self._store.get(DEFAULTS), own)
        except InvalidSettings as exc:
            return await self._repo_page(repo, request, own, str(exc))
        await self._store.save(self._store.scope(repo), own)
        return RedirectResponse(f"{self._repo_url(repo)}?saved", 303)

    # --- Defaults ------------------------------------------------------------------------

    async def defaults(self, request: Request) -> Response:
        self._auth.require(request)
        return await self._defaults_page(request)

    async def _defaults_page(
        self, request: Request, own: ReviewSettings | None = None, error: str = ""
    ) -> Response:
        return await self._settings_page(
            title="Defaults",
            own=own or await self._store.get(DEFAULTS),
            action="/defaults",
            is_repo=False,
            learned=[],
            app=None,
            saved="saved" in request.query_params,
            error=error,
        )

    async def save_defaults(self, request: Request) -> Response:
        self._auth.require(request)
        form = await read_form(request)
        own: ReviewSettings | None = None
        try:
            own = settings_from_form({**form, "own_kinds": ["1"]}, enabled=False)
            await self._check(own, ReviewSettings())
        except InvalidSettings as exc:
            return await self._defaults_page(request, own, str(exc))
        await self._store.save(DEFAULTS, own)
        return RedirectResponse("/defaults?saved", 303)

    # --- Skills --------------------------------------------------------------------------

    async def skills(self, request: Request) -> Response:
        self._auth.require(request)
        return await self._skills_page(request.query_params.get("uploaded", ""))

    async def _skills_page(self, uploaded: str = "", error: str = "") -> Response:
        skills = await self._store.skills()
        return render(
            "skills.html",
            status=400 if error else 200,
            skills=skills,
            uploaded=[s.name for s in skills if s.name in uploaded.split(",")],
            error=error,
        )

    async def upload_skills(self, request: Request) -> Response:
        self._auth.require(request)
        size = request.headers.get("content-length", "")
        too_large = f"Upload at most {MAX_UPLOAD_BYTES >> 20} MB."
        if not size.isdecimal() or int(size) > MAX_UPLOAD_BYTES + 10_000:  # the form around it
            return await self._skills_page(error=too_large)
        async with request.form(max_files=1, max_fields=5) as form:
            file = form.get("file")
            data = await file.read() if isinstance(file, UploadFile) else b""
            name = (file.filename or "") if isinstance(file, UploadFile) else ""
        try:
            if not data:
                raise InvalidSettings("Choose a file first.")
            skills = await asyncio.to_thread(read_skills, name, data)
        except InvalidSettings as exc:
            return await self._skills_page(error=str(exc))
        for skill in skills:
            await self._store.upload_skill(skill)
        return RedirectResponse(
            f"/skills?{urlencode({'uploaded': ','.join(s.name for s in skills)})}", 303
        )

    @staticmethod
    def _skill_page(*, new: bool, error: str = "", **values: Any) -> Response:
        fields = {"name": "", "description": "", "content": "", "on_by_default": True}
        fields |= {"files": [], **values}
        return render("skill.html", status=400 if error else 200, new=new, error=error, **fields)

    async def new_skill(self, request: Request) -> Response:
        self._auth.require(request)
        return self._skill_page(new=True)

    async def create_skill(self, request: Request) -> Response:
        self._auth.require(request)
        return await self._save_skill(request, name=None)

    async def skill(self, name: str, request: Request) -> Response:
        self._auth.require(request)
        row = await self._store.skill(name)
        if row is None:
            raise HTTPException(404, "no such skill")
        return self._skill_page(
            new=False,
            name=row.name,
            description=row.description,
            content=row.content,
            on_by_default=row.on_by_default,
            files=[(f.path, len(f.content)) for f in row.files],
        )

    async def save_skill(self, name: str, request: Request) -> Response:
        self._auth.require(request)
        if await self._store.skill(name) is None:
            raise HTTPException(404, "no such skill")
        return await self._save_skill(request, name=name)

    async def _save_skill(self, request: Request, name: str | None) -> Response:
        form = {key: values[0] for key, values in (await read_form(request)).items()}
        values = {
            "name": name or form.get("name", ""),
            "description": form.get("description", ""),
            "content": form.get("content", ""),
        }
        on_by_default = "on_by_default" in form
        try:
            skill = parse_skill(**values)
            await self._store.save_skill(skill, on_by_default=on_by_default, new=name is None)
        except InvalidSettings as exc:
            return self._skill_page(
                new=name is None, error=str(exc), on_by_default=on_by_default, **values
            )
        return RedirectResponse("/skills", 303)

    async def delete_skill(self, name: str, request: Request) -> Response:
        self._auth.require(request)
        await self._store.delete_skill(name)
        return RedirectResponse("/skills", 303)
