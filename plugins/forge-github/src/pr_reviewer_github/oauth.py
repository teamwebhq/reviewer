"""Finding out who somebody is on GitHub."""

from __future__ import annotations

from typing import Any

import httpx

from pr_reviewer.plugins import PluginError

HEADERS = {"User-Agent": "pr-reviewer"}


async def account(
    web_url: str,
    api_url: str,
    form: dict[str, str],
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Exchange a code for the name of the account. The token that comes with it isn't kept."""
    try:
        async with httpx.AsyncClient(transport=transport, timeout=30, headers=HEADERS) as client:
            given = await client.post(
                f"{web_url}/login/oauth/access_token",
                data=form,
                headers={"Accept": "application/json"},
            )
            token = _json(given).get("access_token")  # errors come with status 200
            if not token:
                raise PluginError(f"GitHub said {_json(given).get('error') or given.status_code}")
            user = await client.get(
                f"{api_url}/user",
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {token}",
                },
            )
    except httpx.HTTPError as exc:
        raise PluginError(f"could not reach GitHub: {type(exc).__name__}") from exc
    if not (login := _json(user).get("login")):
        raise PluginError(f"GitHub didn't say who you are ({user.status_code})")
    return str(login)


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
