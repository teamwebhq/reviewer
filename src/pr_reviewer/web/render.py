"""Turning templates into responses, and forms into values."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from jinja2 import Environment, PackageLoader, StrictUndefined
from markupsafe import Markup, escape

MAX_FORM_BYTES = 1024 * 1024

_env = Environment(
    loader=PackageLoader("pr_reviewer.web"),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)


def _prose(text: str) -> Markup:
    """Text by an agent: escaped, with `code`, **bold** and paragraphs, which it likes to use."""
    return Markup("".join(f"<p>{part}</p>" for part in re.split(r"\n{2,}", _inline(text))))


def _inline(text: str) -> Markup:
    html = str(escape(text.strip()))
    html = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", html)
    return Markup(re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", html))


_env.filters["prose"] = _prose
_env.filters["inline"] = _inline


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
