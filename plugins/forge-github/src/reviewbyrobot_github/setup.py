"""Creates the GitHub App through GitHub's App Manifest flow."""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from reviewbyrobot.domain import SetupField, SetupRedirect, SetupResult, SetupStep
from reviewbyrobot.plugins import PluginError
from reviewbyrobot.robots import names

STEP = SetupStep(
    id="github-app",
    title="Create the GitHub App",
    redirect_flow=True,
    fields=[
        SetupField(
            name="name",
            label="Name",
            secret=False,
            max_length=34,  # GitHub's limit
            help="People see this next to every comment, and it has to be unique on GitHub. "
            "Pick one, or make up your own.",
        ),
        SetupField(
            name="organization",
            label="Organization that will own the App",
            secret=False,
            required=False,
            help="Leave empty to create it on your own account. A private App can only be "
            "installed on the account that owns it.",
        ),
    ],
)


INSTALL_LABEL = "Install it on GitHub"


def step(current: str, logo_url: str | None, install_url: str | None = None) -> SetupStep:
    name, organization = STEP.fields
    name = name.model_copy(update={"suggestions": names(60)})
    return STEP.model_copy(
        update={
            "fields": [name, organization],
            "current": current,
            "logo_url": logo_url,
            "install_url": install_url,
            "install_label": INSTALL_LABEL,
        }
    )


def settings_url(web_url: str, app: dict[str, Any]) -> str:
    """The App's own settings, where its owner can upload a logo. There is no API for that."""
    owner = app.get("owner") or {}
    org = f"organizations/{owner['login']}/" if owner.get("type") == "Organization" else ""
    return f"{web_url}/{org}settings/apps/{app['slug']}"


PERMISSIONS = {
    "contents": "write",
    "pull_requests": "write",
    "issues": "write",
    "checks": "write",
    "metadata": "read",
}
EVENTS = [
    "pull_request",
    "pull_request_review",
    "pull_request_review_comment",
    "issue_comment",
    "push",
]


def is_public(base_url: str) -> bool:
    host = urlsplit(base_url).hostname or ""
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host and not host.endswith((".local", ".localhost", ".internal"))


SIGN_IN_PATH = "/auth/callback"


def manifest(name: str, base_url: str, callback_url: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "name": name,  # if it is taken, GitHub's page says so and lets you edit it
        "url": base_url,
        "redirect_url": callback_url,  # for this, once
        "callback_urls": [base_url + SIGN_IN_PATH],  # for people who sign in
        "public": False,
        "default_permissions": PERMISSIONS,
    }
    if is_public(base_url):  # GitHub can't deliver webhooks to a local address
        result["hook_attributes"] = {"url": f"{base_url}/webhooks/github", "active": True}
        result["default_events"] = EVENTS
    return result


def redirect(
    web_url: str, values: Mapping[str, str], base_url: str, callback_url: str, state: str
) -> SetupRedirect:
    organization = values.get("organization")
    name = values.get("name") or names(1)[0]
    owner = f"organizations/{quote(organization, safe='')}/" if organization else ""
    return SetupRedirect(
        url=f"{web_url}/{owner}settings/apps/new?state={quote(state)}",
        fields={"manifest": json.dumps(manifest(name, base_url, callback_url))},
    )


async def convert(
    api_url: str, web_url: str, code: str, transport: httpx.AsyncBaseTransport | None = None
) -> SetupResult:
    """Exchange the one-time code for the new App's credentials."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", code):
        raise PluginError("GitHub did not return a valid code")
    async with httpx.AsyncClient(transport=transport, timeout=30) as client:
        try:
            response = await client.post(
                f"{api_url}/app-manifests/{code}/conversions",
                headers={"Accept": "application/vnd.github+json", "User-Agent": "reviewbyrobot"},
            )
        except httpx.HTTPError as exc:
            raise PluginError(f"could not reach GitHub: {type(exc).__name__}") from exc
    if response.status_code != 201:
        raise PluginError(
            f"GitHub refused to hand over the App's credentials ({response.status_code}). "
            "The code works once, for an hour: start again from /setup."
        )
    app = response.json()
    message = f"Created the GitHub App “{app['name']}”. Now install it on your repositories."
    if not app.get("webhook_secret"):
        message += (
            " It has no webhook, because this reviewer runs on a local address. It can review "
            "and push, but it won't notice new pull requests by itself."
        )
    return SetupResult(
        options={
            "app_id": str(app["id"]),
            "slug": app["slug"],
            "private_key": app["pem"],
            "webhook_secret": app.get("webhook_secret") or "",
            "client_id": app.get("client_id") or "",
            "client_secret": app.get("client_secret") or "",
            "settings_url": settings_url(web_url, app),
            "install_url": f"{app['html_url']}/installations/new",
        },
        message=message,
        next_url=f"{app['html_url']}/installations/new",
        next_label=INSTALL_LABEL,
        logo_url=settings_url(web_url, app),
    )
