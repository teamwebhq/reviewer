"""The setup wizard: collects what each active plugin needs from the person installing."""

from __future__ import annotations

import secrets

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from pr_reviewer.config import Settings
from pr_reviewer.domain import SetupStep
from pr_reviewer.plugin_settings import PluginSettings, SettingsError
from pr_reviewer.plugins.interfaces import Plugin, PluginError, RedirectSetup
from pr_reviewer.plugins.loader import KINDS, Plugins, load
from pr_reviewer.web.auth import Auth
from pr_reviewer.web.render import read_form, render


class SetupWizard:
    def __init__(
        self, settings: Settings, store: PluginSettings, plugins: Plugins, auth: Auth
    ) -> None:
        self.settings = settings
        self.store = store
        self.plugins = plugins
        self.auth = auth
        self._states: dict[str, tuple[str, str]] = {}

    def router(self) -> APIRouter:
        router = APIRouter(prefix="/setup", include_in_schema=False)
        router.add_api_route("", self.index, methods=["GET"])
        router.add_api_route("/{kind}/{step_id}", self.submit, methods=["POST"])
        router.add_api_route("/{kind}/{step_id}/callback", self.callback, methods=["GET"])
        return router

    def _find(self, kind: str, step_id: str) -> tuple[Plugin, SetupStep]:
        if kind in KINDS:
            plugin: Plugin = getattr(self.plugins, kind)
            for step in plugin.setup_steps():
                if step.id == step_id:
                    return plugin, step
        raise HTTPException(404, "no such setup step")

    async def _apply(self, kind: str, options: dict[str, str]) -> None:
        """Save options and restart the plugin with them. If it won't start, save nothing."""
        name = getattr(self.settings, kind)
        merged = {
            **await self.store.get(kind, name),
            **options,
            **self.settings.plugin_options(kind),
        }
        fresh = await load(kind, name, merged)
        try:
            await self.store.save(kind, name, options)
        except BaseException:
            await fresh.aclose()
            raise
        old = getattr(self.plugins, kind)
        setattr(self.plugins, kind, fresh)
        await old.aclose()

    async def index(self, request: Request) -> Response:
        if token := request.query_params.get("token"):
            return self.auth.sign_in(request, token, "/setup")
        self.auth.require(request)
        sections = []
        for kind in KINDS:
            plugin: Plugin = getattr(self.plugins, kind)
            # Saved values never go back to the browser, only the fact that they are there.
            saved = set(await self.store.get(kind, getattr(self.settings, kind)))
            sections.append((kind, plugin.name, saved, plugin.setup_steps()))
        return render("setup.html", sections=sections)

    async def submit(self, kind: str, step_id: str, request: Request) -> Response:
        self.auth.require(request)
        plugin, step = self._find(kind, step_id)
        form = {name: values[0].strip() for name, values in (await read_form(request)).items()}
        values = {f.name: form[f.name] for f in step.fields if form.get(f.name)}
        try:
            if step.redirect_flow:
                return self._redirect(plugin, kind, step, values, request)
            await self._apply(kind, values)
        except (PluginError, SettingsError) as exc:
            return problem(exc)
        return RedirectResponse("/setup", 303)

    def _redirect(
        self, plugin: Plugin, kind: str, step: SetupStep, values: dict[str, str], request: Request
    ) -> Response:
        if not isinstance(plugin, RedirectSetup):
            raise PluginError(f"{plugin.name} has a redirect step but doesn't implement it")
        self.store.check_writable()  # before sending anyone away to create something
        state = secrets.token_urlsafe(24)
        self._states[state] = (kind, step.id)
        base = self.auth.base_url(request)
        target = plugin.setup_redirect(
            step.id,
            values,
            base_url=base,
            callback_url=f"{base}/setup/{kind}/{step.id}/callback",
            state=state,
        )
        return render("setup_redirect.html", title=step.title, target=target)

    async def callback(self, kind: str, step_id: str, request: Request) -> Response:
        self.auth.require(request)
        params = dict(request.query_params)
        # The state proves that this reviewer started the flow. Without that check, a crafted
        # link could connect the reviewer to someone else's account.
        if self._states.pop(params.get("state", ""), None) != (kind, step_id):
            raise HTTPException(400, "unknown or already used setup link; start again from /setup")
        plugin, step = self._find(kind, step_id)
        try:
            if not isinstance(plugin, RedirectSetup):
                raise PluginError(f"{plugin.name} can't finish this step")
            result = await plugin.finish_setup(step_id, params)
            await self._apply(kind, result.options)
        except (PluginError, SettingsError) as exc:
            return problem(exc)
        return render("setup_done.html", title=step.title, result=result)


def problem(exc: Exception) -> Response:
    return render("problem.html", status=400, message=str(exc), back="/setup")
