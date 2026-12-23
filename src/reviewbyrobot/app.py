"""The control plane's FastAPI app."""

from __future__ import annotations

import asyncio
import logging
import re
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from pydantic import TypeAdapter
from sqlalchemy.exc import IntegrityError

from reviewbyrobot import __version__, cleanup
from reviewbyrobot.asked import Asked
from reviewbyrobot.commands import Commands, pr_key
from reviewbyrobot.config import Settings
from reviewbyrobot.conflicts import Resolver
from reviewbyrobot.db import make_engine, make_sessionmaker, run_migrations
from reviewbyrobot.db.models import WebhookDelivery
from reviewbyrobot.domain import PullRequestRef, RepoRef
from reviewbyrobot.environment import JOB, Environments
from reviewbyrobot.events import (
    BranchPushed,
    CommandIssued,
    CommentReplied,
    ForgeEvent,
    PullRequestChanged,
)
from reviewbyrobot.explain import Explainer
from reviewbyrobot.fixes import Fixer
from reviewbyrobot.jobs import JobQueue
from reviewbyrobot.onboarding import JOB as INIT_JOB
from reviewbyrobot.onboarding import Onboarding
from reviewbyrobot.plugin_settings import PluginSettings
from reviewbyrobot.plugins.interfaces import PluginError, WebhookRejected
from reviewbyrobot.plugins.loader import KINDS, Plugins, load_all
from reviewbyrobot.replies import Replier
from reviewbyrobot.reports import artifact_key
from reviewbyrobot.review import Reviewer
from reviewbyrobot.review_settings import ReviewSettingsStore
from reviewbyrobot.web.auth import Auth, NotSignedIn, sign_in_page
from reviewbyrobot.web.pages import SettingsPages
from reviewbyrobot.web.readers import Readers
from reviewbyrobot.web.report import ReportPage
from reviewbyrobot.web.setup import SetupWizard

log = logging.getLogger(__name__)
CONFLICT_DELAY_S = 15  # right after a push, a forge may still give the old answer
MAX_WEBHOOK_BYTES = 25 * 1024 * 1024  # the most that GitHub sends
_event = TypeAdapter(ForgeEvent)


def _pull_request(event: PullRequestChanged | CommandIssued | CommentReplied) -> PullRequestRef:
    return event.comment.pr if isinstance(event, CommentReplied) else event.pr


def _concurrency_key(event: ForgeEvent) -> str | None:
    """What people write is looked at right away, so that they see that it arrived. The work that
    it leads to then waits its turn."""
    if isinstance(event, PullRequestChanged):
        return pr_key(event.pr)
    return None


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
    commands: Commands,
) -> None:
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
                await commands.review(event.pr, force=False)
                if not event.by_self:
                    await commands.resolve(event.pr)
            case BranchPushed() if (await settings.policy(repo)).resolve_conflicts:
                # Forges send nothing when a pull request starts to conflict.
                for ref in await plugins.forge.list_open_pull_requests(
                    repo, base_branch=event.branch
                ):
                    await commands.resolve(ref, delay_s=CONFLICT_DELAY_S)
            case CommandIssued():
                await commands.handle(event)
            case CommentReplied():
                await replier.acknowledge(event)
                await queue.enqueue(
                    "reply",
                    {"event": event.model_dump(mode="json")},
                    concurrency_key=pr_key(event.comment.pr),
                )

    @queue.handler("reply")
    async def handle_reply(payload: dict[str, Any]) -> None:
        await replier.handle(CommentReplied.model_validate(payload["event"]))

    @queue.handler("review")
    async def handle_review(payload: dict[str, Any]) -> None:
        ref = PullRequestRef.model_validate(payload["pr"])
        if await settings.enabled(ref.repo):  # it may have been switched off since
            review = await reviewer.review(ref, force=payload["force"])
            # Also without a new review: an earlier attempt may have stopped right after posting.
            if ids := await fixer.promised(ref):
                await commands.fix(ref, None, ids)
            if review is None or review.own_work:
                return  # the report's explanation still holds
            if not await commands.explain(ref):
                await explainer.share(ref)  # the review is all the report will have

    @queue.handler("explain")
    async def handle_explain(payload: dict[str, Any]) -> None:
        ref = PullRequestRef.model_validate(payload["pr"])
        if await settings.enabled(ref.repo):
            await explainer.explain(ref)

    @queue.handler("try")
    async def handle_try(payload: dict[str, Any]) -> None:
        ref = PullRequestRef.model_validate(payload["pr"])
        if await settings.enabled(ref.repo):
            asked = Asked.model_validate(payload["asked"])
            await explainer.try_again(ref, asked, payload["before"])

    @queue.handler("fix")
    async def handle_fix(payload: dict[str, Any]) -> None:
        ref = PullRequestRef.model_validate(payload["pr"])
        if await settings.enabled(ref.repo):
            asked = payload["asked"]
            await fixer.fix(ref, payload["ids"], Asked.model_validate(asked) if asked else None)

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
        queue = JobQueue(sessions, concurrency=settings.worker_concurrency)
        explainer = Explainer(sessions, loaded, store, settings.public_url)
        onboarding = Onboarding(sessions, loaded, settings.public_url, store)
        commands = Commands(sessions, loaded, queue, explainer, onboarding)
        app.include_router(ReportPage(sessions, readers, commands, review_settings).router())
        auth.announce()
        register_handlers(
            queue,
            loaded,
            Reviewer(sessions, loaded, settings.public_url, store),
            Replier(sessions, loaded, store),
            Fixer(sessions, loaded, store),
            Resolver(sessions, loaded, store),
            review_settings,
            Environments(sessions, loaded, store),
            explainer,
            cleanup.Cleanup(sessions, loaded, settings.keep_pictures_days),
            onboarding,
            commands,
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

    app = FastAPI(title="Review By Robot", version=__version__, lifespan=lifespan)

    app.add_exception_handler(NotSignedIn, sign_in_page)
    app.mount("/static", StaticFiles(packages=[("reviewbyrobot.web", "static")]))

    @app.get("/healthz")
    async def healthz(request: Request) -> dict[str, Any]:
        p: Plugins = request.app.state.plugins
        return {
            "status": "ok",
            "version": __version__,
            "busy": await request.app.state.queue.busy(),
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
        # Anyone can post here, and the signature can only be checked once the body is read.
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_WEBHOOK_BYTES:
                raise HTTPException(413, "webhook too large")
        try:
            events = await forge.parse_webhook(dict(request.headers), body)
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
