"""The setup wizard: collects what each active plugin needs from the person installing.

It is opened with a token (SETUP_TOKEN, or one printed in the log), because whoever completes
it decides which accounts the reviewer uses.
"""

from __future__ import annotations

import logging
import secrets
from html import escape
from urllib.parse import parse_qsl

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from pr_reviewer.config import Settings
from pr_reviewer.domain import SetupField, SetupStep
from pr_reviewer.plugin_settings import PluginSettings, SettingsError
from pr_reviewer.plugins.interfaces import Plugin, PluginError, RedirectSetup
from pr_reviewer.plugins.loader import KINDS, Plugins, load

log = logging.getLogger(__name__)
COOKIE = "setup_token"
MAX_FORM_BYTES = 256 * 1024

STYLE = """
body { font: 16px/1.5 system-ui, sans-serif; max-width: 40rem; margin: 3rem auto; padding: 0 1rem;
       color-scheme: light dark; }
section { border-top: 1px solid #8886; padding: 1rem 0; }
label { display: block; margin: .75rem 0; }
input { display: block; width: 100%; box-sizing: border-box; padding: .5rem; font: inherit; }
button { padding: .5rem 1rem; font: inherit; }
small { opacity: .75; }
"""


def page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        f"<!doctype html><html lang=en><meta charset=utf-8>"
        f'<meta name=viewport content="width=device-width"><title>{escape(title)}</title>'
        f"<style>{STYLE}</style><h1>{escape(title)}</h1>{body}",
        status_code=status,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "strict-origin",
            "X-Frame-Options": "DENY",
        },
    )


def render_field(field: SetupField, saved: bool) -> str:
    # A saved value is never sent back to the browser. Leaving its field empty keeps it.
    hint = "Saved. Leave empty to keep it." if saved else escape(field.help)
    if field.help_url:
        hint += f' <a href="{escape(field.help_url)}" rel=noreferrer target=_blank>Where?</a>'
    return (
        f"<label>{escape(field.label)}"
        f'<input name="{escape(field.name)}" type="{"password" if field.secret else "text"}"'
        f" autocomplete=off{' required' if field.required and not saved else ''}>"
        f"<small>{hint}</small></label>"
    )


def render_step(kind: str, step: SetupStep, saved: set[str]) -> str:
    fields = "".join(render_field(f, f.name in saved) for f in step.fields)
    button = "Continue" if step.redirect_flow else "Save"
    return (
        f"<h3>{escape(step.title)}</h3>"
        f'<form method=post action="/setup/{escape(kind)}/{escape(step.id)}">'
        f"{fields}<button>{button}</button></form>"
    )


class SetupWizard:
    def __init__(self, settings: Settings, store: PluginSettings, plugins: Plugins) -> None:
        self.settings = settings
        self.store = store
        self.plugins = plugins
        self.token = settings.setup_token or secrets.token_urlsafe(24)
        self._states: dict[str, tuple[str, str]] = {}

    def announce(self) -> None:
        if self.settings.setup_token is None:
            base = (self.settings.public_url or "http://localhost:<port>").rstrip("/")
            log.info("setup wizard: %s/setup?token=%s", base, self.token)

    def router(self) -> APIRouter:
        router = APIRouter(prefix="/setup", include_in_schema=False)
        router.add_api_route("", self.index, methods=["GET"])
        router.add_api_route("/{kind}/{step_id}", self.submit, methods=["POST"])
        router.add_api_route("/{kind}/{step_id}/callback", self.callback, methods=["GET"])
        return router

    def _valid(self, token: str | None) -> bool:
        return secrets.compare_digest((token or "").encode(), self.token.encode())

    def _authorize(self, request: Request) -> None:
        if not self._valid(request.cookies.get(COOKIE)):
            raise HTTPException(401, "open the setup link from the reviewer's log first")

    def _base_url(self, request: Request) -> str:
        return (self.settings.public_url or str(request.base_url)).rstrip("/")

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
        if "token" in request.query_params:
            if not self._valid(request.query_params["token"]):
                raise HTTPException(401, "wrong setup token")
            response = RedirectResponse("/setup", 303)
            response.set_cookie(
                COOKIE,
                self.token,
                httponly=True,
                samesite="lax",  # sent when GitHub redirects back, not with cross-site POSTs
                secure=self._base_url(request).startswith("https://"),
                path="/setup",
            )
            return response
        self._authorize(request)
        body = ""
        for kind in KINDS:
            plugin: Plugin = getattr(self.plugins, kind)
            saved = set(await self.store.get(kind, getattr(self.settings, kind)))
            steps = "".join(render_step(kind, s, saved) for s in plugin.setup_steps())
            body += (
                f"<section><h2>{kind.title()}: {escape(plugin.name)}</h2>"
                f"{'<p>Settings saved.</p>' if saved else ''}"
                f"{steps or '<p>Nothing to set up.</p>'}</section>"
            )
        return page("Set up the reviewer", body)

    async def submit(self, kind: str, step_id: str, request: Request) -> Response:
        self._authorize(request)
        plugin, step = self._find(kind, step_id)
        raw = await request.body()
        if len(raw) > MAX_FORM_BYTES:
            raise HTTPException(413, "form too large")
        form = dict(parse_qsl(raw.decode(errors="replace")))
        values = {f.name: form[f.name].strip() for f in step.fields if form.get(f.name, "").strip()}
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
        base = self._base_url(request)
        target = plugin.setup_redirect(
            step.id,
            values,
            base_url=base,
            callback_url=f"{base}/setup/{kind}/{step.id}/callback",
            state=state,
        )
        fields = "".join(
            f'<input type=hidden name="{escape(k)}" value="{escape(v)}">'
            for k, v in target.fields.items()
        )
        return page(
            step.title,
            f'<form method=post action="{escape(target.url)}">{fields}<button>Continue</button>'
            "</form>",
        )

    async def callback(self, kind: str, step_id: str, request: Request) -> Response:
        self._authorize(request)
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
        body = f"<p>{escape(result.message)}</p>"
        if result.next_url:
            body += f'<p><a href="{escape(result.next_url)}">Next step</a></p>'
        return page(f"{step.title}: done", f"{body}<p><a href=/setup>Back to setup</a></p>")


def problem(exc: Exception) -> Response:
    return page(
        "That didn't work", f"<p>{escape(str(exc))}</p><p><a href=/setup>Back to setup</a></p>", 400
    )
