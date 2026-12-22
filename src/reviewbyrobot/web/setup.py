"""The setup wizard: collects what each active plugin needs from the person installing."""

from __future__ import annotations

import secrets
from typing import Literal, NamedTuple

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from reviewbyrobot.config import Settings
from reviewbyrobot.domain import SetupField, SetupStep
from reviewbyrobot.plugin_settings import PluginSettings, SettingsError
from reviewbyrobot.plugins.interfaces import Plugin, PluginError, RedirectSetup
from reviewbyrobot.plugins.loader import KINDS, Plugins, load
from reviewbyrobot.web.auth import Auth
from reviewbyrobot.web.render import read_form, render


class FieldView(NamedTuple):
    field: SetupField
    state: Literal["environment", "saved", "empty"]
    value: str  # only ever filled in for fields that aren't secret


class StepView(NamedTuple):
    step: SetupStep
    fields: list[FieldView]
    done: bool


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
        router.add_api_route("/status", self.status, methods=["GET"])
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

    async def _apply(self, kind: str, options: dict[str, str], *, remove: str = "") -> None:
        """Save options and restart the plugin with them. If it won't start, save nothing."""
        name = getattr(self.settings, kind)
        saved = await self.store.get(kind, name)
        saved.pop(remove, None)
        merged = {
            **saved,
            **options,
            **self.settings.plugin_options(kind),
        }
        fresh = await load(kind, name, merged)
        try:
            await self.store.save(kind, name, options)
            if remove:
                await self.store.remove(kind, name, remove)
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
            saved = await self.store.get(kind, getattr(self.settings, kind))
            fixed = self.settings.plugin_options(kind)
            steps = [self._view(step, saved, fixed) for step in plugin.setup_steps()]
            sections.append((kind, plugin.name, steps))
        return render("setup.html", sections=sections)

    async def status(self, request: Request) -> dict[str, dict[str, bool]]:
        """Which steps are done, by kind of plugin. For the installer in deploy/railway."""
        self.auth.require(request)
        done: dict[str, dict[str, bool]] = {}
        for kind in KINDS:
            plugin: Plugin = getattr(self.plugins, kind)
            saved = await self.store.get(kind, getattr(self.settings, kind))
            fixed = self.settings.plugin_options(kind)
            done[kind] = {s.id: self._view(s, saved, fixed).done for s in plugin.setup_steps()}
        return done

    @staticmethod
    def _view(step: SetupStep, saved: dict[str, str], fixed: dict[str, str]) -> StepView:
        fields = []
        for field in step.fields:
            # A redirect step's fields are inputs to the redirect. They are never saved.
            found = {} if step.redirect_flow else {**saved, **fixed}
            value = found.get(field.name, "")
            state = "environment" if field.name in fixed else "saved" if value else "empty"
            # A saved secret never goes back to the browser, only the fact that it is there.
            fields.append(FieldView(field, state, "" if field.secret else value))
        done = bool(step.current) or any(f.state != "empty" for f in fields)
        return StepView(step, fields, done)

    async def submit(self, kind: str, step_id: str, request: Request) -> Response:
        self.auth.require(request)
        plugin, step = self._find(kind, step_id)
        form = {name: values[0].strip() for name, values in (await read_form(request)).items()}
        values = {f.name: form[f.name] for f in step.fields if form.get(f.name)}
        try:
            if step.redirect_flow:
                return self._redirect(plugin, kind, step, values, request)
            if remove := form.get("remove", ""):
                if remove not in {f.name for f in step.fields if not f.required}:
                    raise PluginError("that can't be removed, only changed")
                await self._apply(kind, {}, remove=remove)
            else:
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
