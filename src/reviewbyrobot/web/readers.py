"""Who may read a report: people who can read its repository, signed in with their account on the
forge. Whoever is signed in to the web UI may too. A forge that has no sign-in leaves reports open
to anyone who has the address."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from reviewbyrobot.commands import may_ask
from reviewbyrobot.domain import Permission, RepoRef
from reviewbyrobot.plugins.interfaces import PluginError, SignIn
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.web.auth import Auth
from reviewbyrobot.web.render import render

COOKIE = "reader"
PENDING = "reader_sign_in"  # between leaving for the forge and coming back
CALLBACK = "/auth/callback"
SESSION_S = 7 * 24 * 3600
PENDING_S = 600
PERMISSION_CACHE_S = 300  # a report that is being written reloads itself every few seconds


class Readers:
    def __init__(self, plugins: Plugins, auth: Auth) -> None:
        self._plugins = plugins
        self._auth = auth
        self._allowed: dict[tuple[RepoRef, str], tuple[float, bool]] = {}

    def router(self) -> APIRouter:
        router = APIRouter(include_in_schema=False)
        router.add_api_route("/report/{token}/sign-in", self.leave, methods=["GET"])
        router.add_api_route(CALLBACK, self.come_back, methods=["GET"])
        return router

    @property
    def _forge(self) -> SignIn | None:
        forge = self._plugins.forge
        return forge if isinstance(forge, SignIn) and forge.sign_in_label else None

    def _callback_url(self, request: Request) -> str:
        return self._auth.base_url(request) + CALLBACK

    def _user(self, request: Request) -> str | None:
        """The account that the cookie is for. It only counts on the forge that vouched for it."""
        return self._opened("reader", request.cookies.get(COOKIE, ""))

    def _seal(self, purpose: str, user: str, seconds: int) -> str:
        account = base64.urlsafe_b64encode(user.encode()).decode()
        expires = str(int(time.time()) + seconds)
        return f"{account}.{expires}.{self._sign(purpose, account, expires)}"

    def _opened(self, purpose: str, sealed: str) -> str | None:
        """Whom something sealed is for, if we sealed it for this purpose and it still counts."""
        account, _, rest = sealed.partition(".")
        expires, _, signature = rest.partition(".")
        expected = self._sign(purpose, account, expires)
        if not hmac.compare_digest(signature.encode(), expected.encode()):
            return None
        return base64.urlsafe_b64decode(account).decode() if int(expires) > time.time() else None

    def _sign(self, purpose: str, account: str, expires: str) -> str:
        return self._auth.sign(f"{purpose}\0{self._plugins.forge.name}\0{account}\0{expires}")

    def agent_pass(self, request: Request, token: str) -> str:
        """Lets a coding agent read one report for as long as the person who opened it may."""
        user = None if self._auth.signed_in(request) else self._user(request)
        return self._seal(f"agent {token}", user or "", SESSION_S)

    async def agent_may_read(self, repo: RepoRef, token: str, sealed: str) -> bool:
        user = self._opened(f"agent {token}", sealed)
        if user is None:
            return False
        # Without an account it was made for the web UI's owner, or needs no sign-in at all.
        return not user or await self._may_read(repo, user)

    async def may_ask(self, request: Request, repo: RepoRef) -> str | None:
        """Who is asking for changes to the code: their account, or "" for whoever is signed in to
        the web UI. None if they may not."""
        if self._auth.signed_in(request):
            return ""
        user = self._user(request) if self._forge else None
        if user is None:
            return None
        try:
            return user if may_ask(await self._plugins.forge.permission(repo, user)) else None
        except PluginError:
            return None

    def base_url(self, request: Request) -> str:
        return self._auth.base_url(request)

    def require_same_origin(self, request: Request) -> None:
        self._auth.require_same_origin(request)

    async def _may_read(self, repo: RepoRef, user: str) -> bool:
        now, key = time.monotonic(), (repo, user)
        at, allowed = self._allowed.get(key, (-PERMISSION_CACHE_S, False))
        if now - at >= PERMISSION_CACHE_S:
            allowed = await self._plugins.forge.permission(repo, user) is not Permission.NONE
            self._allowed = {
                k: v for k, v in self._allowed.items() if now - v[0] < PERMISSION_CACHE_S
            }
            if allowed:  # someone who was just given access shouldn't have to wait
                self._allowed[key] = now, True
        return allowed

    async def refuse(self, request: Request, repo: RepoRef, token: str) -> Response | None:
        """What to show instead of a report, or None if this person may read it."""
        forge = self._forge
        if forge is None or self._auth.signed_in(request):
            return None
        user = self._user(request)
        if user is None:
            return self._page(401, token=token)
        try:
            if await self._may_read(repo, user):
                return None
        except PluginError as exc:
            return self._page(502, token=token, problem=f"Couldn't check your access: {exc}")
        return self._page(403, token=token, user=user)

    def _page(self, status: int, *, token: str = "", user: str = "", problem: str = "") -> Response:
        response = render(
            "report_sign_in.html",
            status=status,
            forge=self._forge.sign_in_label if self._forge else "",
            icon=self._forge.sign_in_icon if self._forge else "",
            token=token,
            user=user,
            problem=problem,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    async def leave(self, token: str, request: Request) -> Response:
        forge = self._forge
        if forge is None or not re.fullmatch(r"[\w-]+", token, re.ASCII):
            raise HTTPException(404)
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        digest = hashlib.sha256(verifier.encode()).digest()
        url = forge.sign_in_url(
            callback_url=self._callback_url(request),
            state=state,
            code_challenge=base64.urlsafe_b64encode(digest).decode().rstrip("="),
            choose_account="switch" in request.query_params,
        )
        response = RedirectResponse(url, 303)
        # In the browser that started this, so that nobody can be signed in by a link they got.
        self._set(request, response, PENDING, f"{state}.{verifier}.{token}", PENDING_S)
        return response

    def _set(self, request: Request, response: Response, name: str, value: str, age: int) -> None:
        response.set_cookie(
            name,
            value,
            max_age=age,
            httponly=True,
            samesite="lax",
            secure=self._auth.secure(request),
        )

    async def come_back(self, request: Request) -> Response:
        forge = self._forge
        if forge is None:
            raise HTTPException(404)
        params = request.query_params
        state, _, rest = request.cookies.get(PENDING, "").partition(".")
        verifier, _, token = rest.partition(".")
        if not re.fullmatch(r"[\w-]+", token, re.ASCII):  # a cookie is no more ours than a link
            token = ""
        if not state or not hmac.compare_digest(state.encode(), params.get("state", "").encode()):
            return self._page(400, problem="That took too long. Open the report again.")
        if "code" not in params:
            return self._page(400, token=token, problem="You weren't signed in.")
        try:
            user = await forge.finish_sign_in(
                params["code"], callback_url=self._callback_url(request), code_verifier=verifier
            )
        except PluginError as exc:
            return self._page(502, token=token, problem=f"Couldn't sign you in: {exc}")
        response = RedirectResponse(f"/report/{token}" if token else "/", 303)
        self._set(request, response, COOKIE, self._seal("reader", user, SESSION_S), SESSION_S)
        response.delete_cookie(PENDING)
        return response
