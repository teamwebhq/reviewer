"""Pictures of the app's pages, before and after a pull request."""

from __future__ import annotations

import json
import logging
import shlex
from dataclasses import dataclass
from importlib.resources import files
from typing import Any

from pr_reviewer.repo_config import RepoConfig
from pr_reviewer.workspace import CommandFailed, Workspace

log = logging.getLogger(__name__)
PLAYWRIGHT = "1.66.1"
TOOLS = "browser"  # next to the checkout, so that nothing of this ends up in it
FOLDER = "screenshots"


@dataclass(frozen=True)
class Shot:
    route: str
    status: int
    png: bytes
    file: str = ""


async def install_browser(space: Workspace) -> None:
    """A failure isn't fatal: without a browser there are just no screenshots."""
    installed = f"{TOOLS}/{PLAYWRIGHT}"
    try:
        await space.execute(
            f"[ -e {installed} ] || {{ mkdir -p {TOOLS} && cd {TOOLS} && npm init -y >/dev/null && "
            f"npm install --silent --no-audit --no-fund playwright@{PLAYWRIGHT} && "
            "npx playwright install --with-deps chromium-headless-shell >/dev/null && "
            f"touch {PLAYWRIGHT}; }}"
        )
    except CommandFailed as exc:
        log.warning("could not install a browser: %s", exc)


async def take(space: Workspace, config: RepoConfig, name: str) -> dict[str, Shot]:
    """Pictures of the configured pages, by route. Pages that can't be shown are left out."""
    assert config.preview
    wanted = config.preview.screenshots
    job: dict[str, Any] = {
        "base": f"http://localhost:{config.preview.port}",
        "login": wanted.login.model_dump() if wanted.login else None,
        "routes": wanted.routes,
        "out": f"../{FOLDER}/{name}",
    }
    script = files("pr_reviewer").joinpath("screenshots.js").read_bytes()
    try:
        await install_browser(space)
        await space.write_file(f"{TOOLS}/screenshots.js", script)
        done = await space.execute(
            f"cd {TOOLS} && node screenshots.js {shlex.quote(json.dumps(job))}"
        )
    except CommandFailed as exc:
        log.warning("no screenshots: %s", exc)
        return {}
    result = json.loads(done.stdout)
    if result["problem"]:
        log.warning("no screenshots: %s", result["problem"])
    shots = {}
    for page in result["pages"]:
        if page["problem"]:
            log.warning("no screenshot of %s: %s", page["route"], page["problem"])
            continue
        png = await space.read_file(f"{FOLDER}/{name}/{page['file']}")
        shots[page["route"]] = Shot(page["route"], page["status"], png, page["file"])
    return shots
