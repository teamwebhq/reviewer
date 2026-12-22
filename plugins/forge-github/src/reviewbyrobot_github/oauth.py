"""Finding out who somebody is on GitHub."""

from __future__ import annotations

from typing import Any

import httpx

from reviewbyrobot.plugins import PluginError

LOGO = (
    "M8 0c4.42 0 8 3.58 8 8a8.013 8.013 0 0 1-5.45 7.59c-.4.08-.55-.17-.55-.38 0-.27.01-1.13.01-2.2"
    " 0-.75-.25-1.23-.54-1.48 1.78-.2 3.65-.88 3.65-3.95 0-.88-.31-1.59-.82-2.15.08-.2.36-1.02-.08"
    "-2.12 0 0-.67-.22-2.2.82-.64-.18-1.32-.27-2-.27-.68 0-1.36.09-2 .27-1.53-1.03-2.2-.82-2.2-.82"
    "-.44 1.1-.16 1.92-.08 2.12-.51.56-.82 1.28-.82 2.15 0 3.06 1.86 3.75 3.64 3.95-.23.2-.44.55"
    "-.51 1.07-.46.21-1.61.55-2.33-.66-.15-.24-.6-.83-1.23-.82-.67.01-.27.38.01.53.34.19.73.9.82"
    " 1.13.16.45.68 1.31 2.69.94 0 .67.01 1.3.01 1.49 0 .21-.15.45-.55.38A7.995 7.995 0 0 1 0 8"
    "c0-4.42 3.58-8 8-8Z"
)
HEADERS = {"User-Agent": "reviewbyrobot"}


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
