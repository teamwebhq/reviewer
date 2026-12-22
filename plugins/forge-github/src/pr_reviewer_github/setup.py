"""Creates the GitHub App through GitHub's App Manifest flow."""

from __future__ import annotations

import ipaddress
import json
import re
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from pr_reviewer.domain import SetupField, SetupRedirect, SetupResult, SetupStep
from pr_reviewer.plugins import PluginError

STEP = SetupStep(
    id="github-app",
    title="Create the GitHub App",
    redirect_flow=True,
    fields=[
        SetupField(
            name="organization",
            label="Organization that will own the App",
            secret=False,
            required=False,
            help="Leave empty to create it on your own account. A private App can only be "
            "installed on the account that owns it.",
        )
    ],
)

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


def manifest(base_url: str, callback_url: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "name": "PR Reviewer",  # App names are unique across GitHub; its page lets you edit it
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
    web_url: str, organization: str | None, base_url: str, callback_url: str, state: str
) -> SetupRedirect:
    owner = f"organizations/{quote(organization, safe='')}/" if organization else ""
    return SetupRedirect(
        url=f"{web_url}/{owner}settings/apps/new?state={quote(state)}",
        fields={"manifest": json.dumps(manifest(base_url, callback_url))},
    )


async def convert(
    api_url: str, code: str, transport: httpx.AsyncBaseTransport | None = None
) -> SetupResult:
    """Exchange the one-time code for the new App's credentials."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", code):
        raise PluginError("GitHub did not return a valid code")
    async with httpx.AsyncClient(transport=transport, timeout=30) as client:
        try:
            response = await client.post(
                f"{api_url}/app-manifests/{code}/conversions",
                headers={"Accept": "application/vnd.github+json", "User-Agent": "pr-reviewer"},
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
        },
        message=message,
        next_url=f"{app['html_url']}/installations/new",
    )
