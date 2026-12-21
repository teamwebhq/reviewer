"""The control plane's FastAPI app."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import TypeAdapter
from sqlalchemy.exc import IntegrityError

from pr_reviewer import __version__
from pr_reviewer.config import Settings
from pr_reviewer.db import make_engine, make_sessionmaker, run_migrations
from pr_reviewer.db.models import WebhookDelivery
from pr_reviewer.domain import Permission, PullRequestRef
from pr_reviewer.events import (
    BranchPushed,
    CommandIssued,
    CommentReplied,
    ForgeEvent,
    PullRequestChanged,
)
from pr_reviewer.jobs import JobQueue
from pr_reviewer.plugin_settings import PluginSettings
from pr_reviewer.plugins.interfaces import WebhookRejected
from pr_reviewer.plugins.loader import KINDS, Plugins, load_all
from pr_reviewer.replies import Replier
from pr_reviewer.review import Reviewer
from pr_reviewer.review_settings import ReviewSettingsStore
from pr_reviewer.web.auth import Auth, NotSignedIn, sign_in_page
from pr_reviewer.web.pages import SettingsPages
from pr_reviewer.web.setup import SetupWizard

log = logging.getLogger(__name__)
_event = TypeAdapter(ForgeEvent)


def _pull_request(event: PullRequestChanged | CommandIssued | CommentReplied) -> PullRequestRef:
    return event.comment.pr if isinstance(event, CommentReplied) else event.pr


def _concurrency_key(event: ForgeEvent) -> str | None:
    if isinstance(event, BranchPushed):
        return None
    pr = _pull_request(event)
    return f"{pr.repo.forge}:{pr.repo.full_name}#{pr.number}"


def register_handlers(
    queue: JobQueue,
    plugins: Plugins,
    reviewer: Reviewer,
    replier: Replier,
    settings: ReviewSettingsStore,
) -> None:
    async def enqueue_review(event: PullRequestChanged | CommandIssued, *, force: bool) -> None:
        key = _concurrency_key(event)
        await queue.enqueue(
            "review",
            {"pr": event.pr.model_dump(mode="json"), "force": force},
            concurrency_key=key,
            dedupe_key=f"review:{key}:{force}",
        )

    @queue.handler("forge_event")
    async def handle_forge_event(payload: dict[str, Any]) -> None:
        event = _event.validate_python(payload["event"])
        log.info("received %s (delivery %s)", event.type, event.delivery_id)
        repo = event.repo if isinstance(event, BranchPushed) else _pull_request(event).repo
        if not await settings.enabled(repo):
            log.info("ignored: reviews are off for %s", repo.full_name)
            return
        match event:
            case PullRequestChanged() if event.action != "closed" and not event.by_self:
                await enqueue_review(event, force=False)
            case CommandIssued(command="review"):
                permission = await plugins.forge.permission(event.pr.repo, event.author)
                if permission in (Permission.WRITE, Permission.ADMIN):
                    await enqueue_review(event, force=True)
            case CommentReplied():
                await queue.enqueue(
                    "reply",
                    {"event": event.model_dump(mode="json")},
                    concurrency_key=_concurrency_key(event),
                )
        # Milestone 5 adds merge conflicts.

    @queue.handler("reply")
    async def handle_reply(payload: dict[str, Any]) -> None:
        await replier.handle(CommentReplied.model_validate(payload["event"]))

    @queue.handler("review")
    async def handle_review(payload: dict[str, Any]) -> None:
        ref = PullRequestRef.model_validate(payload["pr"])
        if await settings.enabled(ref.repo):  # it may have been switched off since
            await reviewer.review(ref, force=payload["force"])


async def load_configured(settings: Settings, store: PluginSettings) -> Plugins:
    """The selected plugins, with the options from the setup wizard and the environment."""
    selected = {kind: getattr(settings, kind) for kind in KINDS}
    options = {  # env vars win over what the setup wizard saved
        kind: {**await store.get(kind, name), **settings.plugin_options(kind)}
        for kind, name in selected.items()
    }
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
        app.include_router(SettingsPages(sessions, loaded, review_settings, auth).router())
        auth.announce()
        queue = JobQueue(sessions, concurrency=settings.worker_concurrency)
        register_handlers(
            queue, loaded, Reviewer(sessions, loaded), Replier(sessions, loaded), review_settings
        )
        app.state.settings = settings
        app.state.sessions = sessions
        app.state.plugins = loaded
        app.state.queue = queue
        if settings.start_worker:
            await queue.start()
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
