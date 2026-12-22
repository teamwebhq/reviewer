"""The control plane's FastAPI app."""

from __future__ import annotations

import asyncio
import logging
import re
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import TypeAdapter
from sqlalchemy.exc import IntegrityError

from pr_reviewer import __version__, cleanup
from pr_reviewer.config import Settings
from pr_reviewer.conflicts import Resolver
from pr_reviewer.db import make_engine, make_sessionmaker, run_migrations
from pr_reviewer.db.models import WebhookDelivery
from pr_reviewer.domain import Permission, PullRequestRef, RepoRef
from pr_reviewer.environment import JOB, Environments
from pr_reviewer.events import (
    BranchPushed,
    CommandIssued,
    CommentReplied,
    ForgeEvent,
    PullRequestChanged,
)
from pr_reviewer.explain import Explainer
from pr_reviewer.fixes import Fixer
from pr_reviewer.jobs import JobQueue
from pr_reviewer.onboarding import JOB as INIT_JOB
from pr_reviewer.onboarding import Onboarding
from pr_reviewer.plugin_settings import PluginSettings
from pr_reviewer.plugins.interfaces import PluginError, WebhookRejected
from pr_reviewer.plugins.loader import KINDS, Plugins, load_all
from pr_reviewer.replies import Replier
from pr_reviewer.reports import artifact_key
from pr_reviewer.review import Reviewer
from pr_reviewer.review_settings import ReviewSettingsStore
from pr_reviewer.web.auth import Auth, NotSignedIn, sign_in_page
from pr_reviewer.web.pages import SettingsPages
from pr_reviewer.web.readers import Readers
from pr_reviewer.web.report import ReportPage
from pr_reviewer.web.setup import SetupWizard

log = logging.getLogger(__name__)
CONFLICT_DELAY_S = 15  # right after a push, a forge may still give the old answer
_event = TypeAdapter(ForgeEvent)


def _pull_request(event: PullRequestChanged | CommandIssued | CommentReplied) -> PullRequestRef:
    return event.comment.pr if isinstance(event, CommentReplied) else event.pr


def _pr_key(pr: PullRequestRef) -> str:
    return f"{pr.repo.forge}:{pr.repo.full_name}#{pr.number}"


def _concurrency_key(event: ForgeEvent) -> str | None:
    if isinstance(event, BranchPushed):
        return None
    return _pr_key(_pull_request(event))


def register_handlers(
    queue: JobQueue,
    plugins: Plugins,
    reviewer: Reviewer,
    replier: Replier,
    fixer: Fixer,
    resolver: Resolver,
    settings: ReviewSettingsStore,
    environments: Environments,
    explainer: Explainer,
    pictures: cleanup.Cleanup,
    onboarding: Onboarding,
) -> None:
    async def enqueue_review(event: PullRequestChanged | CommandIssued, *, force: bool) -> None:
        key = _concurrency_key(event)
        await queue.enqueue(
            "review",
            {"pr": event.pr.model_dump(mode="json"), "force": force},
            concurrency_key=key,
            dedupe_key=f"review:{key}:{force}",
        )

    async def enqueue_conflicts(ref: PullRequestRef, *, delay_s: float = 0, **asked: Any) -> None:
        key = _pr_key(ref)
        await queue.enqueue(
            "conflicts",
            {"pr": ref.model_dump(mode="json"), **asked},
            concurrency_key=key,
            dedupe_key=None if asked else f"conflicts:{key}",
            delay_s=delay_s,
        )

    async def enqueue_fixes(ref: PullRequestRef, ids: list[str] | None) -> None:
        payload = {"pr": ref.model_dump(mode="json"), "ids": ids}
        await queue.enqueue("fix", payload, concurrency_key=_pr_key(ref))

    async def handle_command(event: CommandIssued) -> None:
        permission = await plugins.forge.permission(event.pr.repo, event.author)
        if permission not in (Permission.WRITE, Permission.ADMIN):
            return
        match event.command:
            case "review":
                await enqueue_review(event, force=True)
            case "fix":
                await enqueue_fixes(event.pr, None)
            case "resolve":
                await enqueue_conflicts(event.pr, asked=True, hint=event.args)
            case "init":
                await onboarding.begin(event.pr.repo, event.pr)

    @queue.handler("forge_event")
    async def handle_forge_event(payload: dict[str, Any]) -> None:
        event = _event.validate_python(payload["event"])
        log.info("received %s (delivery %s)", event.type, event.delivery_id)
        repo = event.repo if isinstance(event, BranchPushed) else _pull_request(event).repo
        if not await settings.enabled(repo):
            log.info("ignored: reviews are off for %s", repo.full_name)
            return
        match event:
            case PullRequestChanged() if event.action != "closed":
                # Our own pushes too. This waits for the job that pushed, which has the same key.
                await enqueue_review(event, force=False)
                if not event.by_self:
                    await enqueue_conflicts(event.pr)
            case BranchPushed() if (await settings.policy(repo)).resolve_conflicts:
                # Forges send nothing when a pull request starts to conflict.
                for ref in await plugins.forge.list_open_pull_requests(
                    repo, base_branch=event.branch
                ):
                    await enqueue_conflicts(ref, delay_s=CONFLICT_DELAY_S)
            case CommandIssued():
                await handle_command(event)
            case CommentReplied():
                await queue.enqueue(
                    "reply",
                    {"event": event.model_dump(mode="json")},
                    concurrency_key=_concurrency_key(event),
                )

    @queue.handler("reply")
    async def handle_reply(payload: dict[str, Any]) -> None:
        await replier.handle(CommentReplied.model_validate(payload["event"]))

    @queue.handler("review")
    async def handle_review(payload: dict[str, Any]) -> None:
        ref = PullRequestRef.model_validate(payload["pr"])
        if await settings.enabled(ref.repo):  # it may have been switched off since
            review = await reviewer.review(ref, force=payload["force"])
            if review is None:
                return
            if ids := await fixer.automatic(review, ref):
                await enqueue_fixes(ref, ids)
            if review.own_work:
                return  # the report's explanation still holds
            if await explainer.announce(ref):
                # Under its own key: replies and fixes shouldn't have to wait for this.
                key = f"explain:{_pr_key(ref)}"
                payload = {"pr": ref.model_dump(mode="json")}
                await queue.enqueue(
                    "explain", payload, concurrency_key=key, dedupe_key=key, max_attempts=1
                )

    @queue.handler("explain")
    async def handle_explain(payload: dict[str, Any]) -> None:
        ref = PullRequestRef.model_validate(payload["pr"])
        if await settings.enabled(ref.repo):
            await explainer.explain(ref)

    @queue.handler("fix")
    async def handle_fix(payload: dict[str, Any]) -> None:
        ref = PullRequestRef.model_validate(payload["pr"])
        if await settings.enabled(ref.repo):
            await fixer.fix(ref, payload["ids"])

    @queue.handler("conflicts")
    async def handle_conflicts(payload: dict[str, Any]) -> None:
        ref = PullRequestRef.model_validate(payload["pr"])
        if await settings.enabled(ref.repo):
            await resolver.resolve(
                ref, asked=payload.get("asked", False), hint=payload.get("hint", "")
            )

    @queue.handler(JOB)
    async def handle_environment(payload: dict[str, Any]) -> None:
        ref = PullRequestRef.model_validate(payload["pr"])
        if await settings.enabled(ref.repo):
            pr = await plugins.forge.get_pull_request(ref)
            await environments.refresh(pr)

    @queue.handler(INIT_JOB)
    async def handle_init(payload: dict[str, Any]) -> None:
        asked_on = payload["asked_on"]
        await onboarding.run(
            RepoRef.model_validate(payload["repo"]),
            PullRequestRef.model_validate(asked_on) if asked_on else None,
        )

    @queue.handler(cleanup.JOB)
    async def handle_pictures(payload: dict[str, Any]) -> None:
        # First, so that a failure doesn't end the series.
        await queue.enqueue(cleanup.JOB, dedupe_key=cleanup.JOB, delay_s=cleanup.EVERY_S)
        await pictures.sweep()


async def load_configured(settings: Settings, store: PluginSettings) -> Plugins:
    """The selected plugins, with the options from the setup wizard and the environment."""
    selected = {kind: getattr(settings, kind) for kind in KINDS}
    options = {  # env vars win over what the setup wizard saved
        kind: {**await store.get(kind, name), **settings.plugin_options(kind)}
        for kind, name in selected.items()
    }
    options["store"].setdefault("root", str(settings.database_path.parent / "artifacts"))
    return await load_all(selected, options)


def create_app(settings: Settings | None = None, *, plugins: Plugins | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
        await asyncio.to_thread(run_migrations, settings.database_path)
        engine = make_engine(settings.database_path)
        sessions = make_sessionmaker(engine)
        store = PluginSettings(sessions, settings.encryption_key)
        loaded = plugins or await load_configured(settings, store)
        auth = Auth(settings)
        review_settings = ReviewSettingsStore(sessions)
        app.include_router(auth.router())
        app.include_router(SetupWizard(settings, store, loaded, auth).router())
        app.include_router(SettingsPages(sessions, loaded, review_settings, auth, store).router())
        readers = Readers(loaded, auth)
        app.include_router(readers.router())
        app.include_router(ReportPage(sessions, readers).router())
        auth.announce()
        queue = JobQueue(sessions, concurrency=settings.worker_concurrency)
        register_handlers(
            queue,
            loaded,
            Reviewer(sessions, loaded, settings.public_url, store),
            Replier(sessions, loaded, store),
            Fixer(sessions, loaded, store),
            Resolver(sessions, loaded, store),
            review_settings,
            Environments(sessions, loaded, store),
            Explainer(sessions, loaded, store),
            cleanup.Cleanup(sessions, loaded, settings.keep_pictures_days),
            Onboarding(sessions, loaded, settings.public_url, store),
        )
        app.state.settings = settings
        app.state.sessions = sessions
        app.state.plugins = loaded
        app.state.queue = queue
        app.state.review_settings = review_settings
        if settings.start_worker:
            await queue.start()
            await queue.enqueue(cleanup.JOB, dedupe_key=cleanup.JOB)
        try:
            yield
        finally:
            await queue.stop()
            if plugins is None:
                await loaded.aclose()
            await engine.dispose()

    app = FastAPI(title="PR Reviewer", version=__version__, lifespan=lifespan)

    app.add_exception_handler(NotSignedIn, sign_in_page)

    @app.get("/healthz")
    async def healthz(request: Request) -> dict[str, Any]:
        p: Plugins = request.app.state.plugins
        return {
            "status": "ok",
            "version": __version__,
            "plugins": {kind: getattr(p, kind).name for kind in KINDS},
        }

    @app.get("/screenshots/{picture}.png", include_in_schema=False)
    async def screenshot(picture: str, request: Request) -> Response:
        """Open to anyone with the address, because the forge has to fetch it. It can't be
        guessed."""
        if not re.fullmatch(r"[0-9a-f]{32}", picture):
            raise HTTPException(404)
        try:
            png = await request.app.state.plugins.store.get(artifact_key(picture))
        except PluginError:
            raise HTTPException(404) from None
        headers = {
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
            "X-Robots-Tag": "noindex",
        }
        return Response(png, media_type="image/png", headers=headers)

    @app.post("/webhooks/{forge_name}", status_code=202)
    async def webhook(forge_name: str, request: Request) -> dict[str, Any]:
        forge = request.app.state.plugins.forge
        if forge_name != forge.name:
            raise HTTPException(404, f"no active forge named {forge_name!r}")
        try:
            events = await forge.parse_webhook(dict(request.headers), await request.body())
        except WebhookRejected as exc:
            raise HTTPException(401, str(exc)) from exc

        queued = []
        for event in events:
            try:
                async with request.app.state.sessions.begin() as session:
                    session.add(WebhookDelivery(forge=forge.name, delivery_id=event.delivery_id))
            except IntegrityError:
                continue  # already seen this delivery
            job_id = await request.app.state.queue.enqueue(
                "forge_event",
                {"event": event.model_dump(mode="json")},
                concurrency_key=_concurrency_key(event),
            )
            queued.append(job_id)
        return {"queued": queued}

    return app
