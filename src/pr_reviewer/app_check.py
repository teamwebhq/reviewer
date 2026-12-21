"""Starting the app before a review, and showing people what the pull request does to its pages."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_reviewer.domain import PullRequest
from pr_reviewer.environment import App
from pr_reviewer.findings import Findings
from pr_reviewer.plugins.interfaces import PluginError
from pr_reviewer.plugins.loader import Plugins
from pr_reviewer.screenshots import FOLDER, Shot, take

log = logging.getLogger(__name__)
COMMENT = "app"  # there is one comment about this, which is kept up to date


def artifact_key(picture: str) -> str:
    return f"screenshots/{picture}.png"


@dataclass
class Look:
    """How the app does with the pull request, compared with before it."""

    started_before: bool | None = None  # None: not tried
    before: dict[str, Shot] = field(default_factory=dict)
    after: dict[str, Shot] = field(default_factory=dict)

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
        self._public_url = public_url.rstrip("/") if public_url else None

    async def look(self, app: App, pr: PullRequest) -> Look:
        """Start the app on the pull request and leave it running. Pictures are taken of the code
        it branched off from too, so that other people's changes don't show up as its own."""
        look = Look()
        if app.env is None or app.set_up_failed:
            return look
        space = app.space
        if app.config.routes:
            await space.check_out(space.merge_base)
            look.started_before = await app.start()
            if look.started_before:
                look.before = await take(space, app.config, "before")
            await space.check_out_head(pr.head_sha)
        if await app.start():
            if app.config.routes:
                look.after = await take(space, app.config, "after")
        elif look.started_before is None:
            problem, output = app.problem, app.output
            await space.check_out(space.merge_base)
            look.started_before = await app.start()
            await space.check_out_head(pr.head_sha)
            app.running, app.problem, app.output = False, problem, output
        return look

    async def report(self, app: App, pr: PullRequest, look: Look) -> None:
        """Comment if there is something to see, or if an earlier comment is out of date."""
        text = self._problem(app, pr, look) if app.problem else await self._pages(pr, look)
        commented = (await self._findings.state(pr.ref)).app_comment
        if not text:
            if not commented:
                return
            text = "The app starts, and the pages I looked at are the same as before."
        await self._plugins.forge.comment(pr.ref, text, sticky_key=COMMENT)
        if not commented:
            await self._findings.update_state(pr.ref, app_comment=True)

    @staticmethod
    def _problem(app: App, pr: PullRequest, look: Look) -> str:
        text = f"**I couldn't start the app**: {app.problem}."
        if look.started_before:
            text += f" It does start without this pull request, on `{pr.base_branch}`."
        elif look.started_before is False:
            text += " That isn't because of this pull request: it doesn't start without it either."
        if app.output:
            fence = "`" * 4
            text += f"\n\n<details><summary>Output</summary>\n\n{fence}\n{app.output}\n{fence}\n"
            text += "</details>"
        return text

    async def _publish(self, shot: Shot) -> str:
        picture = uuid4().hex
        await self._plugins.store.put(artifact_key(picture), shot.png, "image/png")
        return f'<img src="{self._public_url}/screenshots/{picture}.png" width="420">'

    async def _pages(self, pr: PullRequest, look: Look) -> str:
        if not look.changed:
            return ""
        parts = ["**What changes in the app**"]
        for route in look.changed:
            before, after = look.before.get(route), look.after[route]
            title = f"`{route}`"
            if after.status >= 400:
                title += f" now answers {after.status}"
                title += f", and {before.status} before" if before else ""
            is_new = before is None or (before.status == 404 and after.status < 400)
            if not self._public_url:
                parts.append(f"- {title}{' is new' if is_new else ''}")
            elif is_new or before is None:
                parts.append(f"{title}{' (new)' if before else ''}\n\n{await self._publish(after)}")
            else:
                parts.append(
                    f"{title}\n\n| Before | After |\n|---|---|\n"
                    f"| {await self._publish(before)} | {await self._publish(after)} |"
                )
        note = f"Pictures of {pr.head_sha[:7]}, compared with what it branched off from."
        same = [f"`{route}`" for route in look.after if route not in look.changed]
        if same:
            note += f" No difference: {', '.join(same)}."
        parts.append(f"<sub>{note}</sub>")
        return "\n\n".join(parts)

    async def look_and_report(self, app: App, pr: PullRequest) -> Look:
        look = await self.look(app, pr)
        if app.env or app.problem:
            try:
                await self.report(app, pr, look)
            except PluginError as exc:  # the review matters more
                log.warning("could not comment on the app of %s: %s", pr.ref, exc)
        return look
