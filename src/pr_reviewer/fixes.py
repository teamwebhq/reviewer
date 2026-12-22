"""Fixing findings: one commit each, all pushed together."""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_reviewer.db.models import FindingRow, ReviewRow
from pr_reviewer.domain import (
    AgentTask,
    AgentTaskKind,
    CommentRef,
    Patch,
    PullRequest,
    PullRequestRef,
    ThreadComment,
    ThreadRef,
)
from pr_reviewer.environment import App, Environments
from pr_reviewer.findings import OPEN, Findings
from pr_reviewer.plugin_settings import PluginSettings
from pr_reviewer.plugins.interfaces import HeadMoved, PluginError, UnsupportedOperation
from pr_reviewer.plugins.loader import Plugins
from pr_reviewer.reports import Reports
from pr_reviewer.review_settings import Policy, ReviewSettingsStore
from pr_reviewer.workspace import IDENTITY, WORKDIR, CommandFailed

log = logging.getLogger(__name__)
ATTEMPTS = 2  # the second is for when someone pushes while we work
TRIES = 2  # at one fix: the second gets to see which tests the first broke
MAX_AT_ONCE = 10
# Another bot that answers each of our pushes with one of its own would otherwise keep us going.
MAX_AUTOMATIC_PER_PR = 20
# When repairs of our own changes keep needing repairs, a person should look.
MAX_ROUNDS = 3


class AgentFailed(Exception):
    pass


class Fix(BaseModel):
    fixed: bool = Field(description="Whether you changed the code as asked")
    not_a_problem: bool = Field(
        default=False,
        description="True if you checked, and the problem doesn't exist. Leave it out if it does, "
        "but you didn't solve it",
    )
    commit_message: str = Field(
        default="", description="A subject line of at most 72 characters, saying what changed"
    )
    explanation: str = Field(
        description="One to three sentences for the thread: what you changed and how you checked "
        "it, or why you changed nothing"
    )


def conversation(finding: FindingRow, thread: list[ThreadComment]) -> str:
    text = f"""\
<finding file="{finding.file}" line="{finding.line}">
{finding.title}

{finding.body}

Suggested fix: {finding.proposed_fix or "(none)"}
</finding>

<thread>
"""
    for comment in thread[1:]:  # the first one is the finding
        text += f"{'you' if comment.by_self else comment.author}: {comment.body}\n\n"
    return text + "</thread>\n"


def context(pr: PullRequest, app: App, policy: Policy) -> str:
    text = f"""\
You review pull requests. This is about "{pr.title}" by {pr.author}, which is checked out in the
current directory. See its changes with `git diff {app.space.merge_base} HEAD`.
{app.for_agent()}"""
    if policy.instructions:
        text += f"""
Instructions from the people who run this reviewer:

<instructions>
{policy.instructions}
</instructions>
"""
    return text


FIX_RULES = """
First work out the whole rule that is broken. The comment may only give one example of it, so see
where else the code, its comments or its callers state the rule. Solve all of that, and check your
change with values just below, at and just above each limit, and with two requests at once if it
reads something and then acts on it.

Change only what this one fix needs, in the style of the code around it. Update or add a test if
the repository has tests for this code. Run the relevant tests or a quick check if you can.

Everything you leave in the working directory becomes one commit, so remove any files that don't
belong in it. Don't commit or push yourself. Refer to other commits by their subject,
because their hashes change when they are pushed. If the problem is already gone, or the fix would
be wrong, change nothing and explain.
"""

TESTED = """
The tests also run by themselves after you finish, and people are told the result. So leave out of
your explanation whether you ran them.
"""

BROKE_TESTS = """
You did this already, and it is committed. But with your change the tests fail, and they pass
without it. Find out why, and repair your change. Only change a test if what it expects is wrong
now. If you can't solve the problem without breaking something else, say that it isn't fixed.

<output>
{output}
</output>

Give the commit message and the explanation for your change as a whole.
"""

UNPROMPTED = """
Nobody asked for this fix. So first make sure that the problem is real. If how to fix it is a
choice that belongs to the author, change nothing, and ask them in your explanation.
"""


async def run_task(
    app: App,
    pr: PullRequest,
    policy: Policy,
    kind: AgentTaskKind,
    prompt: str,
    schema: dict[str, Any],
) -> dict[str, Any]:
    result = await app.space.run_agent(
        AgentTask(
            kind=kind,
            workdir=WORKDIR,
            prompt=context(pr, app, policy) + prompt,
            output_schema=schema,
            skills=policy.skills,
            allow_edits=kind is not AgentTaskKind.ANSWER,
        )
    )
    if not result.ok or result.output is None:
        raise AgentFailed(result.error or "the agent failed")
    return result.output


async def make_fix(
    app: App, pr: PullRequest, policy: Policy, finding: FindingRow, prompt: str
) -> tuple[Fix, Patch | None]:
    """Fix one finding on top of the workspace's current commit. Leaves the workspace clean. A fix
    that breaks the tests gets a second try, and comes back without a patch if that fails too."""
    space = app.space
    tests = bool(app.env and app.env.test)
    prompt += FIX_RULES + (TESTED if tests else "")
    parent = (await space.execute(f"cd {WORKDIR} && git rev-parse HEAD")).stdout.strip()
    broken: tuple[Fix, str] | None = None
    try:
        for _ in range(TRIES):
            again = BROKE_TESTS.format(output=broken[1]) if broken else ""
            output = await run_task(
                app, pr, policy, AgentTaskKind.FIX, prompt + again, Fix.model_json_schema()
            )
            try:
                fix = Fix.model_validate(output)
            except ValidationError as exc:
                raise AgentFailed(f"the agent's answer doesn't fit the schema: {exc}") from exc
            if not fix.fixed:
                break
            message = fix.commit_message.strip() or f"Fix: {finding.title}"
            await space.write_file("message", message.encode())
            # One commit, whatever the agent did to the index or committed by itself.
            await space.execute(
                f"cd {WORKDIR} && git reset -q --soft {parent} && git add -A && "
                "if git diff --cached --quiet; then : >../patch; else "
                f"git {IDENTITY} commit -q --no-verify --no-gpg-sign -F ../message && "
                "git format-patch -1 --binary --stdout >../patch; fi"
            )
            mbox = (await space.read_file("patch")).decode(errors="surrogateescape")
            if not mbox:
                raise AgentFailed("the agent says it fixed the problem, but it changed nothing")
            if name := await space.leaks(mbox, parent):
                raise AgentFailed(f"the change contains the value of {name}")
            if tests:
                output_of_tests = await app.tests_broken_since(parent)
                if output_of_tests is not None:
                    broken = fix, output_of_tests
                    continue
                said = f"{fix.explanation} {app.tests_note}"
                fix = fix.model_copy(update={"explanation": said})
            return fix, Patch(message=message, mbox=mbox, finding_id=finding.id)
    except AgentFailed, CommandFailed, PluginError:
        await space.reset(parent)
        if broken is None:
            raise
        log.warning("the second try at finding %s failed", finding.id, exc_info=True)
    await space.reset(parent)
    return (tests_broke(*broken) if broken else fix), None


def tests_broke(fix: Fix, output: str) -> Fix:
    fence = "`" * 4
    return Fix(
        fixed=False,
        explanation="I tried to fix this, but the tests fail with my change, so I didn't push it. "
        f"What I did: {fix.explanation}\n\n<details><summary>Output of the tests</summary>\n\n"
        f"{fence}\n{output}\n{fence}\n</details>",
    )


def app_note(fix: Fix) -> str:
    """The part of a fix's explanation that belongs in a log: no output of tests."""
    return fix.explanation.partition("\n\n<details>")[0]


def cannot_push(pr: PullRequest) -> str | None:
    if not pr.is_open:
        return "it is closed"
    return "it comes from a fork" if pr.is_fork else None


def comment_of(pr: PullRequestRef, finding: FindingRow) -> CommentRef | None:
    if finding.comment_id is None:
        return None
    thread = ThreadRef(pr=pr, id=finding.thread_id) if finding.thread_id else None
    return CommentRef(pr=pr, id=finding.comment_id, thread=thread)


class Fixer:
    """Fixes several findings at once: those it is sure about after a review, or all of them
    when somebody asks."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        plugins: Plugins,
        saved: PluginSettings | None = None,
    ) -> None:
        self._plugins = plugins
        self._environments = Environments(sessions, plugins, saved)
        self._findings = Findings(sessions)
        self._reports = Reports(sessions)
        self._settings = ReviewSettingsStore(sessions)

    async def automatic(self, review: ReviewRow, ref: PullRequestRef) -> list[str]:
        """The ids of the review's findings to fix without being asked. What we got wrong in
        our own changes is ours to sort out, however sure we are and whatever the settings say
        about other people's code: fixing starts with checking whether the problem is real."""
        policy = await self._settings.policy(ref.repo)
        state = await self._findings.state(ref)
        chosen = [
            f.id
            for f in review.findings
            if policy.fixes(f.severity, f.confidence) or review.own_work
        ]
        if chosen and state.own_rounds >= MAX_ROUNDS:
            what = f"Stopped after {MAX_ROUNDS} rounds of fixes in a row; the rest needs a person"
            await self._reports.log(ref, what)
            return []
        return chosen

    async def fix(self, ref: PullRequestRef, ids: list[str] | None) -> None:
        """Fix the findings with these ids, or if None, every open one because someone asked."""
        try:
            problem = await self._fix(ref, ids)
        except Exception:
            log.exception("could not fix findings on %s#%s", ref.repo.full_name, ref.number)
            problem = "Something went wrong on my side. The reviewer's log has the details."
        if problem and ids is None:
            await self._plugins.forge.comment(ref, problem)
        elif problem:
            log.info("no automatic fixes on %s#%s: %s", ref.repo.full_name, ref.number, problem)

    async def _select(self, ref: PullRequestRef, ids: list[str] | None) -> list[FindingRow]:
        found = [f for f in await self._findings.of(ref) if f.status == OPEN]
        found.sort(key=lambda f: (-f.severity, -f.confidence))
        if ids is None:
            return found[:MAX_AT_ONCE]
        left = MAX_AUTOMATIC_PER_PR - (await self._findings.state(ref)).automatic_fixes
        return [f for f in found if f.id in ids][: max(0, min(MAX_AT_ONCE, left))]

    async def _fix(self, ref: PullRequestRef, ids: list[str] | None) -> str | None:
        """Returns what to tell people if nothing could be done."""
        forge = self._plugins.forge
        policy = await self._settings.policy(ref.repo)
        chosen = await self._select(ref, ids)
        if not chosen:
            return "There are no open findings to fix."
        if ids is not None:
            state = await self._findings.state(ref)
            count = state.automatic_fixes + len(chosen)
            await self._findings.update_state(ref, automatic_fixes=count)
        for _ in range(ATTEMPTS):
            pr = await forge.get_pull_request(ref)
            if problem := cannot_push(pr):
                return f"I can't push fixes to this pull request, because {problem}."
            results: list[tuple[FindingRow, Fix, Patch | None]] = []
            async with self._environments.open(pr) as app:
                await app.start()
                for finding in chosen:
                    thread: list[ThreadComment] = []
                    if finding.thread_id:
                        thread = await forge.get_thread(ThreadRef(pr=ref, id=finding.thread_id))
                    prompt = (
                        "\nYou made this comment. Fix the problem:\n\n"
                        + conversation(finding, thread)
                        + (UNPROMPTED if ids is not None else "")
                    )
                    try:
                        fix, patch = await make_fix(app, pr, policy, finding, prompt)
                    except AgentFailed as exc:  # the others may still work out
                        log.warning("could not fix finding %s: %s", finding.id, exc)
                        continue
                    results.append((finding, fix, patch))
            if not results:
                return "I couldn't fix any of the open findings. The reviewer's log says why."
            try:
                patches = [patch for _, _, patch in results if patch]
                commits = await forge.push(pr, patches) if patches else []
            except HeadMoved:
                log.info("%s#%s moved during fixes; starting over", ref.repo.full_name, ref.number)
                continue
            except UnsupportedOperation as exc:
                return f"I couldn't push the fixes: {exc}."
            await self._report(pr, results, [c.sha for c in commits], unprompted=ids is not None)
            return None
        return "The branch keeps moving while I work on it. Ask again when it has settled."

    async def _report(
        self,
        pr: PullRequest,
        results: list[tuple[FindingRow, Fix, Patch | None]],
        shas: list[str],
        *,
        unprompted: bool,
    ) -> None:
        remaining = iter(shas)
        done = [(f, fix, next(remaining) if patch else None) for f, fix, patch in results]
        # The database first: if a comment fails, at least the state is right.
        for finding, _, sha in done:
            if sha:
                await self._findings.mark_fixed(finding, sha)
        # On our own changes, a second look that finds no problem is enough to close it.
        closed = [
            finding.id
            for finding, fix, sha in done
            if unprompted
            and not sha
            and fix.not_a_problem
            and await self._findings.on_own_work(finding)
        ]
        for finding, _, _ in done:
            if finding.id in closed:
                await self._findings.dismiss(finding, "")
        if closed and not shas:
            status = await self._findings.check_status(pr.ref)
            await self._plugins.forge.set_status(pr, status)
        if shas:
            await self._findings.pushed(self._plugins.forge, pr, shas[-1], unprompted=unprompted)
        for finding, fix, sha in done:
            settled = finding.id in closed
            did = f"Fixed in {sha[:7]}" if sha else "Tried to fix, but pushed nothing"
            did = "Checked again, and it is no problem" if settled else did
            await self._reports.log(pr.ref, f"{did}: {finding.title}. {app_note(fix)}".strip())
            await self.answer(pr.ref, finding, fix, sha, settled=settled)

    async def answer(
        self,
        ref: PullRequestRef,
        finding: FindingRow,
        fix: Fix,
        sha: str | None,
        *,
        settled: bool,
    ) -> None:
        comment = comment_of(ref, finding)
        if comment is None:
            return
        text = f"Fixed in {sha}. {fix.explanation}" if sha else fix.explanation
        if comment.thread is None:  # it lands among the pull request's other comments
            text = f"**{finding.title}**\n\n{text}"
        try:
            await self._plugins.forge.reply(comment, text)
            if (sha or settled) and comment.thread:
                await self._plugins.forge.resolve_thread(comment.thread)
        except PluginError as exc:
            log.warning("could not report on finding %s: %s", finding.id, exc)
