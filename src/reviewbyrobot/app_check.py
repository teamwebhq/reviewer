"""Starting the app before a review, and showing people what the pull request does to its pages."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot import projections
from reviewbyrobot.domain import PullRequest
from reviewbyrobot.environment import App
from reviewbyrobot.findings import Findings
from reviewbyrobot.plugins.interfaces import PluginError
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.projections import Structure
from reviewbyrobot.repo_config import Projections
from reviewbyrobot.reports import ABOUT, APP, STRUCTURE, Reports, publish
from reviewbyrobot.screenshots import FOLDER, Shot, take

log = logging.getLogger(__name__)
COMMENT = "app"  # there is one comment about this, which is kept up to date


@dataclass
class Look:
    """How the app does with the pull request, compared with before it."""

    started_before: bool | None = None  # None: not tried
    before: dict[str, Shot] = field(default_factory=dict)
    after: dict[str, Shot] = field(default_factory=dict)
    structure_before: Structure = field(default_factory=dict)
    structure_after: Structure = field(default_factory=dict)

    @property
    def changed(self) -> list[str]:
        """Pages that look different. The browser draws the same page the same way every time."""
        return [
            route
            for route, shot in self.after.items()
            if route not in self.before
            or (shot.png, shot.status) != (self.before[route].png, self.before[route].status)
        ]

    def for_agent(self) -> str:
        if not self.after:
            return ""
        changed = ", ".join(self.changed) or "none"
        routes = "\n".join(f"- {shot.file}: {route}" for route, shot in self.after.items())
        return f"""\
There are screenshots of these pages in `../{FOLDER}/after`, and of the same pages without the pull
request in `../{FOLDER}/before`. Pages that look different: {changed}. If there are any, look at
both pictures, and report it if something looks broken.

{routes}

"""


class AppCheck:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        plugins: Plugins,
        public_url: str | None = None,
    ) -> None:
        self._plugins = plugins
        self._findings = Findings(sessions)
        self._reports = Reports(sessions)
        self._public_url = public_url.rstrip("/") if public_url else None

    async def look(self, app: App, pr: PullRequest) -> Look:
        """Start the app on the pull request and leave it running. The code it branched off from
        is looked at too, so that other people's changes don't show up as its own."""
        look, space, config = Look(), app.space, app.config
        runs = app.env is not None and not app.set_up_failed
        await space.check_out(space.merge_base)
        if runs and (config.routes or config.projections != Projections()):
            look.started_before = await app.start()
            if look.started_before and config.routes:
                look.before = await take(space, config, "before")
        look.structure_before = await projections.read(app, space.merge_base)
        await space.check_out_head(pr.head_sha)
        if runs:
            if await app.start():
                if config.routes:
                    look.after = await take(space, config, "after")
            elif look.started_before is None:
                problem, output = app.problem, app.output
                await space.check_out(space.merge_base)
                look.started_before = await app.start()
                await space.check_out_head(pr.head_sha)
                app.running, app.problem, app.output = False, problem, output
        look.structure_after = await projections.read(app, pr.head_sha)
        return look

    async def _report(self, app: App, pr: PullRequest, look: Look) -> None:
        """Fill the report, and point to it from the pull request."""
        pages = []
        for route, after in look.after.items():
            before, changed = look.before.get(route), route in look.changed
            new = changed and (before is None or before.status == 404 > after.status)
            show_before = before if changed and not new else None
            pages.append(
                {
                    "route": route,
                    "changed": changed,
                    "new": new,
                    "status": after.status,
                    "status_before": before.status if before else None,
                    "after": await publish(self._plugins.store, after.png),
                    "before": await publish(self._plugins.store, show_before.png)
                    if show_before
                    else None,
                }
            )
        about = {
            "title": pr.title,
            "author": pr.author,
            "url": pr.url,
            "base_branch": pr.base_branch,
            "head_branch": pr.head_branch,
        }
        data = {
            "configured": app.env is not None,
            "running": app.running,
            "problem": app.problem,
            "output": app.output if app.problem else "",
            "started_before": look.started_before,
            "pages": pages,
        }
        structure = projections.compare(look.structure_before, look.structure_after)
        await self._reports.put(pr, ABOUT, about)
        await self._reports.put(pr, APP, data)
        await self._reports.put(pr, STRUCTURE, {"projections": structure})
        if app.running:
            await self._reports.log(pr.ref, f"Started the app on {pr.head_sha[:7]}")
        elif app.problem:
            await self._reports.log(pr.ref, f"Couldn't start the app on {pr.head_sha[:7]}")
        await self._comment(pr, data)

    async def _comment(self, pr: PullRequest, data: dict[str, Any]) -> None:
        url = await self._reports.link(pr.ref, self._public_url) if self._public_url else ""
        text = self._problem(pr, data) if data["problem"] else self._pages(pr, data["pages"], url)
        if url:
            link = f"**[Open the report]({url})**: the change explained step by step, how the app "
            link += "looks and works with it, and everything I did here."
            text = f"{link}\n\n{text}".strip()
        commented = (await self._findings.state(pr.ref)).app_comment
        if not text:
            if not commented:
                return
            text = "The app starts, and the pages I looked at are the same as before."
        await self._plugins.forge.comment(pr.ref, text, sticky_key=COMMENT)
        if not commented:
            await self._findings.update_state(pr.ref, app_comment=True)

    @staticmethod
    def _problem(pr: PullRequest, data: dict[str, Any]) -> str:
        text = f"**I couldn't start the app**: {data['problem']}."
        if data["started_before"]:
            text += f" It does start without this pull request, on `{pr.base_branch}`."
        elif data["started_before"] is False:
            text += " That isn't because of this pull request: it doesn't start without it either."
        if output := data["output"]:
            fence = "`" * 4
            text += f"\n\n<details><summary>Output</summary>\n\n{fence}\n{output}\n{fence}\n"
            text += "</details>"
        return text

    def _image(self, picture: str, report: str) -> str:
        source = f"{self._public_url}/screenshots/{picture}.png"
        return f'<a href="{report}#picture-{picture}"><img src="{source}" width="420"></a>'

    def _pages(self, pr: PullRequest, pages: list[dict[str, Any]], url: str) -> str:
        if not any(page["changed"] for page in pages):
            return ""
        parts = ["**What changes in the app**"]
        for page in [p for p in pages if p["changed"]]:
            title = f"`{page['route']}`"
            if page["status"] >= 400:
                title += f" now answers {page['status']}"
                title += f", and {page['status_before']} before" if page["status_before"] else ""
            if not url:
                parts.append(f"- {title}{' is new' if page['new'] else ''}")
            elif page["new"]:
                parts.append(f"{title} (new)\n\n{self._image(page['after'], url)}")
            else:
                before, after = self._image(page["before"], url), self._image(page["after"], url)
                parts.append(f"{title}\n\n| Before | After |\n|---|---|\n| {before} | {after} |")
        note = f"Pictures of {pr.head_sha[:7]}, compared with what it branched off from."
        if same := [f"`{page['route']}`" for page in pages if not page["changed"]]:
            note += f" No difference: {', '.join(same)}."
        parts.append(f"<sub>{note}</sub>")
        return "\n\n".join(parts)

    async def look_and_report(self, app: App, pr: PullRequest) -> Look:
        look = await self.look(app, pr)
        try:
            await self._report(app, pr, look)
        except PluginError as exc:  # the review matters more
            log.warning("could not report on the app of %s: %s", pr.ref, exc)
        return look
