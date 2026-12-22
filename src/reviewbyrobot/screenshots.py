"""Pictures of the app's pages, before and after a pull request."""

from __future__ import annotations

import json
import logging
import shlex
from dataclasses import dataclass
from importlib.resources import files

from reviewbyrobot.repo_config import RepoConfig
from reviewbyrobot.workspace import CommandFailed, Workspace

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


async def prepare_browser(space: Workspace, config: RepoConfig, pictures: str) -> None:
    """Put a browser and our scripts in the sandbox. Pictures go to that folder by default."""
    assert config.preview
    login = config.preview.screenshots.login
    fill = {
        field: space.variables.get(value.removeprefix("$"), value) if value[:1] == "$" else value
        for field, value in (login.fill if login else {}).items()
    }
    app = {
        "base": f"http://localhost:{config.preview.port}",
        "login": login.model_dump() | {"fill": fill} if login else None,
        "pictures": f"../{pictures}",
    }
    await install_browser(space)
    await space.write_file(f"{TOOLS}/app.json", json.dumps(app).encode())
    for name in ("session.js", "screenshots.js"):
        script = files("reviewbyrobot").joinpath(name).read_bytes()
        await space.write_file(f"{TOOLS}/{name}", script)


async def take(space: Workspace, config: RepoConfig, name: str) -> dict[str, Shot]:
    """Pictures of the configured pages, by route. Pages that can't be shown are left out."""
    job = {"routes": config.routes, "out": f"../{FOLDER}/{name}"}
    try:
        await prepare_browser(space, config, FOLDER)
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
