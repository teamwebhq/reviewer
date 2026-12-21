"""Turning templates into responses, and forms into values."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from jinja2 import Environment, PackageLoader, StrictUndefined

MAX_FORM_BYTES = 1024 * 1024

_env = Environment(
    loader=PackageLoader("pr_reviewer.web"),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)


def render(template: str, *, status: int = 200, **context: Any) -> HTMLResponse:
    return HTMLResponse(
        _env.get_template(template).render(**context),
        status_code=status,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "strict-origin",
            "X-Frame-Options": "DENY",
        },
    )


async def read_form(request: Request) -> dict[str, list[str]]:
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_FORM_BYTES:
            raise HTTPException(413, "form too large")
    return parse_qs(raw.decode(errors="replace"))
