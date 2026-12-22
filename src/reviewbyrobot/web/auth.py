"""Who may open the web UI: anyone who has opened the sign-in link once.

The link carries a token (SETUP_TOKEN, or one printed in the log at each start). Opening it
leaves a signed cookie, so that a restart doesn't sign anyone out.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
from collections import deque
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from reviewbyrobot.config import DEV_ENCRYPTION_KEY, Settings
from reviewbyrobot.web.render import read_form, render

log = logging.getLogger(__name__)
COOKIE = "session"
SESSION_S = 30 * 24 * 3600
# Wrong tokens a minute, from everyone together: behind a proxy, all requests come from one address.
MAX_WRONG = 30
WRONG_WINDOW_S = 60
SHORT_TOKEN = 16


class NotSignedIn(Exception):
    status = 401


class TooManyTries(NotSignedIn):
    status = 429


async def sign_in_page(request: Request, exc: Exception) -> Response:
    status = exc.status if isinstance(exc, NotSignedIn) else 401
    return render("sign_in.html", status=status, problem=str(exc))


class Auth:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.token = settings.setup_token or secrets.token_urlsafe(24)
        # Everyone knows the default key, so sessions signed with it would be worthless.
        known = settings.encryption_key == DEV_ENCRYPTION_KEY
        secret = secrets.token_hex() if known else settings.encryption_key
        # With the token in the key, changing SETUP_TOKEN signs everyone out.
        self._key = f"session\0{secret}\0{settings.setup_token or ''}".encode()
        self._wrong: deque[float] = deque()

    def announce(self) -> None:
        if self.settings.setup_token is None:
            base = (self.settings.public_url or "http://localhost:<port>").rstrip("/")
            log.info("sign in: %s/login?token=%s", base, self.token)
        elif len(self.settings.setup_token) < SHORT_TOKEN:
            log.warning(
                "SETUP_TOKEN has fewer than %s characters. Whoever guesses it can change every "
                "setting, so use a long random one.",
                SHORT_TOKEN,
            )

    def router(self) -> APIRouter:
        router = APIRouter(include_in_schema=False)
        router.add_api_route("/login", self.login, methods=["GET"])
        router.add_api_route("/login", self.login_form, methods=["POST"])
        router.add_api_route("/logout", self.logout, methods=["POST"])
        return router

    def base_url(self, request: Request) -> str:
        return (self.settings.public_url or str(request.base_url)).rstrip("/")

    def secure(self, request: Request) -> bool:
        """Whether cookies should only travel over HTTPS. A proxy in front says in a header that
        it was used. Someone who sends that header themselves only loses their own cookie."""
        forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
        return self.base_url(request).startswith("https://") or forwarded == "https"

    def sign(self, text: str) -> str:
        return hmac.new(self._key, text.encode(), hashlib.sha256).hexdigest()

    def signed_in(self, request: Request) -> bool:
        expires, _, signature = request.cookies.get(COOKIE, "").partition(".")
        valid = hmac.compare_digest(signature.encode(), self.sign(expires).encode())
        # Other things are signed with the same key. Only a time makes a session.
        return valid and expires.isdecimal() and int(expires) >= time.time()

    def require(self, request: Request) -> None:
        """Raise unless the request comes from someone who is signed in, on our own pages."""
        if not self.signed_in(request):
            raise NotSignedIn()
        self.require_same_origin(request)

    @staticmethod
    def require_same_origin(request: Request) -> None:
        # The cookie isn't sent along with other sites' forms, but it is with those of sites on
        # the same registered domain.
        origin = request.headers.get("origin")
        if request.method != "GET" and origin is not None:
            if urlsplit(origin).netloc != request.headers.get("host"):
                raise HTTPException(403, "this form was sent from another site")

    def sign_in(self, request: Request, token: str, target: str) -> Response:
        # Nothing else stands between the internet and the settings, so guessing has to be slow.
        now = time.monotonic()
        while self._wrong and now - self._wrong[0] >= WRONG_WINDOW_S:
            self._wrong.popleft()
        if len(self._wrong) >= MAX_WRONG:
            raise TooManyTries("Too many wrong tokens. Try again in a minute.")
        if not secrets.compare_digest(token.strip().encode(), self.token.encode()):
            self._wrong.append(now)
            raise NotSignedIn("That token isn't right.")
        expires = str(int(time.time()) + SESSION_S)
        response = RedirectResponse(target, 303)
        response.set_cookie(
            COOKIE,
            f"{expires}.{self.sign(expires)}",
            max_age=SESSION_S,
            httponly=True,
            samesite="lax",  # sent when GitHub redirects back, not with cross-site POSTs
            secure=self.secure(request),
        )
        return response

    async def login(self, request: Request) -> Response:
        if token := request.query_params.get("token"):
            return self.sign_in(request, token, "/")
        return render("sign_in.html", problem="")

    async def login_form(self, request: Request) -> Response:
        self.require_same_origin(request)
        form = await read_form(request)
        return self.sign_in(request, form.get("token", [""])[0], "/")

    async def logout(self, request: Request) -> Response:
        self.require(request)
        response = RedirectResponse("/login", 303)
        response.delete_cookie(COOKIE)
        return response
