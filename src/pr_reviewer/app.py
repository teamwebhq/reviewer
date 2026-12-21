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
from pr_reviewer.events import ForgeEvent
from pr_reviewer.jobs import JobQueue
from pr_reviewer.plugin_settings import PluginSettings
from pr_reviewer.plugins.interfaces import WebhookRejected
from pr_reviewer.plugins.loader import KINDS, Plugins, load_all
from pr_reviewer.setup import SetupWizard

log = logging.getLogger(__name__)
_event = TypeAdapter(ForgeEvent)


def _concurrency_key(event: ForgeEvent) -> str | None:
    pr = getattr(event, "pr", None) or getattr(getattr(event, "comment", None), "pr", None)
    if pr is None:
        return None
    return f"{pr.repo.forge}:{pr.repo.full_name}#{pr.number}"


def register_handlers(queue: JobQueue, plugins: Plugins) -> None:
    @queue.handler("forge_event")
    async def handle_forge_event(payload: dict[str, Any]) -> None:
        event = _event.validate_python(payload["event"])
        # Milestone 2 routes these to the review / reply / conflict flows.
        log.info("received %s (delivery %s)", event.type, event.delivery_id)


def create_app(settings: Settings | None = None, *, plugins: Plugins | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
        await asyncio.to_thread(run_migrations, settings.database_path)
        engine = make_engine(settings.database_path)
        sessions = make_sessionmaker(engine)
        selected = {kind: getattr(settings, kind) for kind in KINDS}
        store = PluginSettings(sessions, settings.encryption_key)
        loaded = plugins or await load_all(
            selected,
            {  # env vars win over what the setup wizard saved
                kind: {**await store.get(kind, name), **settings.plugin_options(kind)}
                for kind, name in selected.items()
            },
        )
        wizard = SetupWizard(settings, store, loaded)
        app.include_router(wizard.router())
        app.state.wizard = wizard
        wizard.announce()
        queue = JobQueue(sessions, concurrency=settings.worker_concurrency)
        register_handlers(queue, loaded)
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
