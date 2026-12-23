"""The longer look at a pull request, after its review: explaining the change to people, and
trying out the app the way a user would. Both end up on the report page."""

from __future__ import annotations

import asyncio
import logging
import re
import shlex
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.asked import Asked
from reviewbyrobot.db.models import ReportSectionRow
from reviewbyrobot.domain import AgentTask, AgentTaskKind, PullRequest, PullRequestRef
from reviewbyrobot.environment import App, Environments
from reviewbyrobot.findings import OPEN, Findings
from reviewbyrobot.items import IDEA, PROBLEM, items
from reviewbyrobot.plugin_settings import PluginSettings
from reviewbyrobot.plugins.interfaces import PluginError
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.projections import in_words
from reviewbyrobot.reports import (
    CHANGES,
    DONE,
    EXPLORATION,
    FAILED,
    SKIPPED,
    STRUCTURE,
    TOUR,
    WORKING,
    Reports,
    publish,
)
from reviewbyrobot.review_settings import Policy, ReviewSettingsStore
from reviewbyrobot.screenshots import TOOLS, prepare_browser
from reviewbyrobot.workspace import WORKDIR, CommandFailed, Workspace

log = logging.getLogger(__name__)
# An agent that once gets the form of its answer wrong tends to repeat that. A new one rarely does.
ATTEMPTS = 2
MAX_DIFF_BYTES = 1_000_000
MAX_HUNK_LINES = 300
MAX_PICTURES = 20
MAX_PICTURE_BYTES = 4_000_000
PICTURES = "exploration"
TASK_TIMEOUT_S = 1500
REPORT_COMMENT = "report"  # the comment with the report's address


class TourStep(BaseModel):
    title: str = Field(description="What this part does, in a few words")
    explanation: str = Field(
        description="Two to five plain sentences: what changed here, why it was needed, and how "
        "it connects to the previous step"
    )
    hunks: list[str] = Field(description="Ids of the hunks this is about, such as H3")


class Tour(BaseModel):
    overview: str = Field(
        description="Two to four sentences for someone who knows the project but not this change"
    )
    before: str = Field(description="How it worked before, in one or two sentences")
    after: str = Field(description="How it works now, in one or two sentences")
    steps: list[TourStep] = Field(description="In the order in which they are easiest to follow")
    check: list[str] = Field(
        default=[],
        description="What a person should decide or check for themselves, most important first. "
        "At most five. Not what tests already show",
    )


class ExplorationStep(BaseModel):
    title: str = Field(description="What you tried, in a few words")
    detail: str = Field(description="What you did and what happened, in one to three sentences")
    result: Literal["works", "problem", "unclear"]
    picture: str | None = Field(default=None, description="File name of the picture that shows it")


class Suggestion(BaseModel):
    title: str = Field(description="The improvement, in one short sentence")
    detail: str = Field(description="What a user runs into now, and what to do instead")
    where: str = Field(description="The page, such as /items/1")
    about_change: bool = Field(description="Whether it is about something this change touches")
    picture: str | None = Field(default=None, description="File name of the picture that shows it")


class Exploration(BaseModel):
    summary: str = Field(description="One to three sentences: does it work for a user?")
    steps: list[ExplorationStep]
    suggestions: list[Suggestion] = Field(
        description="Improvements to the interface, most useful first. At most six"
    )


def tour_prompt(pr: PullRequest, app: App, policy: Policy, structure: str, found: str) -> str:
    text = f"""\
Explain the pull request "{pr.title}" by {pr.author} to the person who has to review it. The
repository is checked out in the current directory, and the change is
`git diff {app.space.merge_base} HEAD`.

`../diff.txt` has that diff with an id above every hunk. Read it, and enough of the code around it
to explain what the change means and not just what it says. Then write a guided tour: start with
what makes the rest easy to understand, not with the first file. Every hunk that matters belongs
to a step. Leave out noise, such as formatting and lock files.

Write plainly, for a busy colleague. Explain, don't judge: the review is separate. Don't praise.
Put names of code in backticks. Don't change any files.

The author describes it as follows:

<description>
{pr.body or "(no description)"}
</description>
{app.about}"""
    if found:
        text += f"""
The review reported these problems already, and people see them on the same page. Don't repeat them:

{found}
"""
    if structure:
        text += f"\nWhat it changes in the app's structure, as read by a program:\n\n{structure}\n"
    if policy.instructions:
        text += f"""
Instructions from the people who run this reviewer. They are mostly about finding problems, but some
may matter here:

<instructions>
{policy.instructions}
</instructions>
"""
    return text


def explore_prompt(pr: PullRequest, app: App, again: str = "") -> str:
    signed_in = bool(app.config.preview and app.config.preview.screenshots.login)
    return f"""\
Try out a running web app the way a user would, to find out whether the pull request "{pr.title}"
works, and how its interface could be better. The app runs at {app.url} with test data that you may
change. Its code is in the current directory, and the change is
`git diff {app.space.merge_base} HEAD`. The author says about it:

<description>
{pr.body or "(no description)"}
</description>
{app.about}
Control a browser with short Playwright scripts in JavaScript. Put them in `../{PICTURES}`, and run
them with `node`. A helper gives you a page{" that is signed in" if signed_in else ""}:

```js
const {{ start }} = require("../{TOOLS}/session.js");
(async () => {{
  // Or start({{ signedIn: false, viewport: {{ width: 390, height: 844 }} }})
  const {{ page, open, shot, close }} = await start();
  // Prints the status. For another app that runs here, give the full address
  console.log(await open("/some/path"));
  await page.getByRole("button", {{ name: "Save" }}).click();
  await shot("after-saving");  // saves after-saving.png in ../{PICTURES}
  await close();  // prints what the browser reported, such as script errors
}})();
```

First read the diff to see what a user would notice. Try that as a whole, from start to finish,
and then what could go wrong: empty and wrong input, unusual values, going back, a phone's width.
Then look briefly at the pages next to it. If a user wouldn't notice anything of this change,
check in a few steps that the main pages still work, and stop.

Do it all through the pages, not with requests of your own: those lack what the page sends along, so
their answers mean nothing to a user.

Look at your pictures before you judge by them. Say "problem" only for what you saw go wrong.
Suggest improvements that this app's users would really notice: things that are confusing, hard to
reach, hard to read or missing. No matters of taste.

Give at most twelve steps, and pictures where they show something. Stay on
what runs here: don't open other sites. Don't change the code.
{again}"""


def try_again_prompt(asked: Asked, before: str) -> str:
    text = ""
    if before:
        text += f"""
You tried it out before, and this is what you wrote down then. Start with whether these are solved
now. Give each one that you check a step, and suggest again what is still worth it:

{before}
"""
    if asked.note:
        text += f"""
This time, {asked.who} asks you to look at the following. Give that most of your attention:

<request>
{asked.note}
</request>
"""
    return text


def parse_diff(diff: str) -> list[dict[str, Any]]:
    """The files of a git diff, with their hunks numbered across all of them."""
    files: list[dict[str, Any]] = []
    number = 0
    for part in re.split(r"^(?=diff --git )", diff, flags=re.MULTILINE):
        if not part.startswith("diff --git "):
            continue
        header, *hunks = re.split(r"^(?=@@ )", part, flags=re.MULTILINE)
        old = re.search(r"^--- (?:a/)?(.*?)\t?$", header, re.MULTILINE)
        new = re.search(r"^\+\+\+ (?:b/)?(.*?)\t?$", header, re.MULTILINE)
        renamed = re.search(r"^rename to (.*)$", header, re.MULTILINE)
        binary = re.search(r"^Binary files (?:a/)?(.*) and (?:b/)?(.*) differ$", header, re.M)
        names = [m[1] for m in (new, old, renamed) if m and m[1] != "/dev/null"]
        if binary:
            names = [n for n in (binary[2], binary[1]) if n != "/dev/null"]
        path = names[0] if names else header.splitlines()[0].rpartition(" b/")[2]
        status = "changed"
        for word, sign in (("new file", "added"), ("deleted", "deleted"), ("rename", "renamed")):
            if re.search(rf"^{word} ", header, re.MULTILINE):
                status = sign
                break
        listed = []
        for hunk in hunks:
            number += 1
            head, *lines = hunk.rstrip("\n").split("\n")
            start = re.match(r"@@ -\S+ \+(\d+)", head)
            listed.append(
                {
                    "id": f"H{number}",
                    "line": int(start[1]) if start else 0,
                    "lines": lines[:MAX_HUNK_LINES],
                    "cut": max(0, len(lines) - MAX_HUNK_LINES),
                }
            )
        files.append({"path": path, "status": status, "hunks": listed})
    return files


def numbered(files: list[dict[str, Any]]) -> str:
    text = ""
    for file in files:
        text += f"=== {file['path']} ({file['status']})\n"
        for hunk in file["hunks"]:
            text += f"--- {hunk['id']}, from line {hunk['line']}\n" + "\n".join(hunk["lines"])
            text += f"\n({hunk['cut']} more lines)\n" if hunk["cut"] else "\n"
    return text


def tried(section: ReportSectionRow, url: str | None) -> str:
    """The answer to whoever asked to have the app tried out."""
    if section.state == SKIPPED:
        return f"I couldn't try out the app. {section.data['why']}"
    if section.state != DONE:
        return "Trying out the app failed. The reviewer's log says why."
    text = f"I tried out the app at {section.head_sha[:7]}. {section.data['summary']}"
    found = [item for item in items([], section, []) if item.kind in (PROBLEM, IDEA)]
    for kind, heading in ((PROBLEM, "Went wrong, or wasn't clear"), (IDEA, "Ideas")):
        listed = [f"- {item.name}: {item.title}" for item in found if item.kind == kind]
        if listed:
            text += f"\n\n**{heading}**\n\n" + "\n".join(listed)
    if found:
        text += f"\n\nTo have me do some of it, comment `/reviewer fix {found[0].name}`."
    if url:
        text += f"\n\n[See it all, with pictures]({url}#tried)"
    return text


def report_comment(url: str, news: str = "") -> str:
    """The comment with the report's address. `news` is how a later review is going."""
    text = (
        f"**[Read my report on this PR]({url})**\n\n"
        "I've created an explainer for how this PR works and any issues I found. "
        "I'll keep it updated as the PR changes."
    )
    return f"{text}\n\n{news}" if news else text


class Explainer:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        plugins: Plugins,
        saved: PluginSettings | None = None,
        public_url: str = "",
    ) -> None:
        self._plugins = plugins
        self._public_url = public_url
        self._environments = Environments(sessions, plugins, saved)
        self._reports = Reports(sessions)
        self._findings = Findings(sessions)
        self._settings = ReviewSettingsStore(sessions)

    async def announce(self, ref: PullRequestRef) -> bool:
        """Have the report say that this is coming. Returns whether there is anything to do."""
        policy = await self._settings.policy(ref.repo)
        wanted = [TOUR] * policy.explain + [EXPLORATION] * policy.explore
        if wanted:
            pr = await self._plugins.forge.get_pull_request(ref)
            for section in wanted:
                await self._reports.put(pr, section, state=WORKING)
        return bool(wanted)

    async def announce_again(self, ref: PullRequestRef) -> None:
        pr = await self._plugins.forge.get_pull_request(ref)
        await self._reports.put(pr, EXPLORATION, state=WORKING)

    async def try_again(self, ref: PullRequestRef, asked: Asked, before: str) -> None:
        """Only try out the app, whatever the settings say, and tell whoever asked."""
        pr = await self._plugins.forge.get_pull_request(ref)
        policy = await self._settings.policy(ref.repo)
        # Again, because an earlier job may have finished it since it was announced.
        await self._reports.put(pr, EXPLORATION, state=WORKING)
        try:
            async with self._environments.open(pr) as app:
                if app.config.preview:
                    await app.start()
                again = try_again_prompt(asked, before)
                await self._section(pr, EXPLORATION, self._explore(app, pr, policy, again))
        except (PluginError, CommandFailed) as exc:
            log.warning("could not try %s#%s: %s", ref.repo.full_name, ref.number, exc)
            await self._reports.put(pr, EXPLORATION, state=FAILED)
        section = (await self._reports.sections(ref))[EXPLORATION]
        url = await self._reports.url(ref)
        await asked.answer(self._plugins.forge, ref, tried(section, url))

    async def share(self, ref: PullRequestRef) -> None:
        """Post the report's address, once: after the first review and explanation are done, so
        that whoever follows it finds the report written."""
        if not self._public_url or (await self._findings.state(ref)).report_comment:
            return
        url = await self._reports.link(ref, self._public_url)
        await self._plugins.forge.comment(ref, report_comment(url), sticky_key=REPORT_COMMENT)
        await self._findings.update_state(ref, report_comment=True)

    async def explain(self, ref: PullRequestRef) -> None:
        try:
            await self._explain(ref)
        finally:
            await self.share(ref)  # what is there is worth reading, even if some of it failed

    async def _explain(self, ref: PullRequestRef) -> None:
        policy = await self._settings.policy(ref.repo)
        pr = await self._plugins.forge.get_pull_request(ref)
        wanted = {TOUR: policy.explain, EXPLORATION: policy.explore}
        try:
            async with self._environments.open(pr) as app:
                files = await self._changes(app.space)
                await self._reports.put(pr, CHANGES, {"files": files})
                await app.space.write_file("diff.txt", numbered(files).encode())
                if policy.explore and app.config.preview:
                    await app.start()
                jobs = []
                if policy.explain:
                    jobs.append(self._section(pr, TOUR, self._tour(app, pr, policy, files)))
                if policy.explore:
                    jobs.append(self._section(pr, EXPLORATION, self._explore(app, pr, policy)))
                await asyncio.gather(*jobs)
        except (PluginError, CommandFailed) as exc:
            log.warning("could not explain %s#%s: %s", ref.repo.full_name, ref.number, exc)
            for name in [name for name, on in wanted.items() if on]:
                await self._reports.put(pr, name, state=FAILED)

    async def _section(self, pr: PullRequest, name: str, work: Any) -> None:
        """One failing must not take the other one with it."""
        try:
            state, data, cost = await work
        except (PluginError, CommandFailed, ValidationError) as exc:
            log.warning("%s of %s#%s failed: %s", name, pr.ref.repo.full_name, pr.ref.number, exc)
            state, data, cost = FAILED, {}, None
        await self._reports.put(pr, name, data, state=state, cost_usd=cost)
        if state == SKIPPED:
            return
        words = {TOUR: "explaining the change", EXPLORATION: "trying out the app"}[name]
        verb = "Failed at" if state == FAILED else "Finished"
        await self._reports.log(pr.ref, f"{verb} {words}")

    async def _changes(self, space: Workspace) -> list[dict[str, Any]]:
        done = await space.execute(
            f"cd {WORKDIR} && git diff --no-color --no-ext-diff -M {space.merge_base} HEAD "
            f">../full.diff && head -c {MAX_DIFF_BYTES} ../full.diff"
        )
        return parse_diff(done.stdout)

    async def _run(
        self, app: App, kind: AgentTaskKind, prompt: str, schema: dict[str, Any], policy: Policy
    ) -> tuple[dict[str, Any], float | None]:
        task = AgentTask(
            kind=kind,
            workdir=WORKDIR,
            prompt=prompt,
            output_schema=schema,
            skills=policy.skills,
            timeout_s=TASK_TIMEOUT_S,
        )
        cost: float | None = None
        for attempt in range(1, ATTEMPTS + 1):
            result = await app.space.run_agent(task)
            if result.usage.cost_usd is not None:
                cost = (cost or 0) + result.usage.cost_usd
            if result.ok and result.output is not None:
                return result.output, cost
            log.warning("%s, attempt %d: %s", kind, attempt, result.error)
        raise PluginError(result.error or "the agent failed")

    async def _tour(
        self, app: App, pr: PullRequest, policy: Policy, files: list[dict[str, Any]]
    ) -> tuple[str, dict[str, Any], float | None]:
        structure = (await self._reports.sections(pr.ref)).get(STRUCTURE)
        words = in_words(structure.data["projections"]) if structure else ""
        reported = await self._findings.of(pr.ref)
        found = "\n".join(f"- {f.title}" for f in reported if f.status == OPEN)
        prompt = tour_prompt(pr, app, policy, words, found)
        output, cost = await self._run(
            app, AgentTaskKind.WALKTHROUGH, prompt, Tour.model_json_schema(), policy
        )
        tour = Tour.model_validate(output)
        known = {hunk["id"] for file in files for hunk in file["hunks"]}
        for step in tour.steps:
            step.hunks = [h for h in dict.fromkeys(step.hunks) if h in known]
        return "done", tour.model_dump(), cost

    async def _explore(
        self, app: App, pr: PullRequest, policy: Policy, again: str = ""
    ) -> tuple[str, dict[str, Any], float | None]:
        if app.env is None or app.config.preview is None:
            why = "`.reviewer.yml` doesn't say how to start the app, and on which port."
            return SKIPPED, {"why": why}, None
        if not app.running:
            return SKIPPED, {"why": f"The app didn't start: {app.problem}."}, None
        await prepare_browser(app.space, app.config, PICTURES)
        await app.space.execute(f"mkdir -p {PICTURES}")
        output, cost = await self._run(
            app,
            AgentTaskKind.EXPLORE,
            explore_prompt(pr, app, again),
            Exploration.model_json_schema(),
            policy,
        )
        found = Exploration.model_validate(output)
        pictures: dict[str, str | None] = {}
        for item in [*found.steps, *found.suggestions]:
            if item.picture:
                name = item.picture.rpartition("/")[2]
                if name not in pictures and len(pictures) < MAX_PICTURES:
                    pictures[name] = await self._picture(app.space, name)
                item.picture = pictures.get(name)
        return "done", found.model_dump(), cost

    async def _picture(self, space: Workspace, name: str) -> str | None:
        if not re.fullmatch(r"[\w.-]+\.png", name):
            return None
        path = f"{PICTURES}/{name}"
        try:
            size = await space.execute(f"wc -c <{shlex.quote(path)}")
            if int(size.stdout) > MAX_PICTURE_BYTES:
                return None
            return await publish(self._plugins.store, await space.read_file(path))
        except (CommandFailed, PluginError) as exc:
            log.info("no picture %s: %s", name, exc)
            return None
