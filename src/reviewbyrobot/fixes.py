"""Fixing findings: one commit each, all pushed together."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.asked import Asked
from reviewbyrobot.db.models import FindingRow, PullRequestRow
from reviewbyrobot.domain import (
    AgentTask,
    AgentTaskKind,
    CommentRef,
    Finding,
    Patch,
    PullRequest,
    PullRequestRef,
    ThreadComment,
    ThreadRef,
)
from reviewbyrobot.environment import App, Environments, TestProblem
from reviewbyrobot.findings import FIXED, OPEN, REQUEST, Findings
from reviewbyrobot.items import IDEA
from reviewbyrobot.plugin_settings import PluginSettings
from reviewbyrobot.plugins.interfaces import HeadMoved, PluginError, UnsupportedOperation
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.reports import Reports
from reviewbyrobot.review_settings import Policy, ReviewSettingsStore
from reviewbyrobot.workspace import IDENTITY, WORKDIR, CommandFailed

log = logging.getLogger(__name__)
ATTEMPTS = 2  # the second is for when someone pushes while we work
TRIES = 2  # at one fix: the second gets to see which tests the first broke
MAX_AT_ONCE = 10
# Another bot that answers each of our pushes with one of its own would otherwise keep us going.
MAX_AUTOMATIC_PER_PR = 20
# When repairs of our own changes keep needing repairs, a person should look.
MAX_ROUNDS = 3

NOT_FIXED = "**I haven't changed anything for this, so it's waiting for you now.**"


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
    test_command: str = Field(
        default="",
        description="If you were told to give one: the command that runs the tests for your change",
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


def assignment(finding: FindingRow, thread: list[ThreadComment], asked: Asked | None) -> str:
    """What to do about one finding, or about something else that a person asked for."""
    who = asked.who if asked else ""
    if finding.origin is None:
        text = f"\nYou made this comment. Fix the problem:\n\n{conversation(finding, thread)}"
    elif finding.origin == REQUEST:
        text = f"\nOn the pull request, {who} asks you to do this:\n\n"
        text += f"<request>\n{finding.body}\n</request>\n"
    else:
        what = "make this improvement" if finding.category == IDEA else "solve this problem"
        text = f"""
You tried out the app as a user, and wrote this down. Now {who} asks you to {what}:

<note>
{finding.title}

{finding.body}
</note>
"""
        if finding.category == IDEA:
            text += "\nMake it look and read like the rest of the app.\n"
    if asked is None:
        return text + UNPROMPTED
    return text + (f"\nThey add: {asked.note}\n" if asked.note else "")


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
As `test_command`, give the command that tests your change. Follow what the repository says about
which tests to run. If it says nothing, run all of them if that takes a few minutes at most, and
otherwise those that matter: the tests that you added or changed, and those of the code that you
touched and of what uses it. It runs in a new shell in the root of the checkout after you finish,
and has to test the code as you leave it. Your change is only pushed if it succeeds. People are told
what ran and how it went, so leave that out of your explanation. If a test fails without your change
too, leave it out of the command, and name it in your explanation. If no test covers your change,
give no command, and say how you checked it.
"""

BROKE_TESTS = """
You did this already, and it is committed. But when I ran your `test_command`, {problem}:

    {command}

Find out why, and repair your change. Only change a test if what it expects is wrong now. If your
change isn't to blame, repair the command, or have it run fewer tests if it took too long. If you
can't solve the problem without breaking something else, say that it isn't fixed.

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
    whose tests don't pass gets a second try, and comes back without a patch if that fails too."""
    space = app.space
    tests = bool(app.env and app.env.test)
    prompt += FIX_RULES + (TESTED if tests else "")
    parent = (await space.execute(f"cd {WORKDIR} && git rev-parse HEAD")).stdout.strip()
    broken: tuple[Fix, TestProblem] | None = None
    try:
        for _ in range(TRIES):
            again = ""
            if broken:
                tried, problem = broken
                again = BROKE_TESTS.format(
                    problem=problem, command=tried.test_command, output=problem.output
                )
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
                note = "I found no tests that cover this, so I ran none."
                if fix.test_command.strip():
                    problem = await app.test(fix.test_command)
                    await space.reset("HEAD")  # tests may leave files behind
                    if problem:
                        broken = fix, problem
                        continue
                    note = f"The tests for this pass: {code(fix.test_command)}"
                said = f"{fix.explanation} {note}"
                fix = fix.model_copy(update={"explanation": said})
            return fix, Patch(message=message, mbox=mbox, finding_id=finding.id)
    except AgentFailed, CommandFailed, PluginError:
        await space.reset(parent)
        if broken is None:
            raise
        log.warning("the second try at finding %s failed", finding.id, exc_info=True)
    await space.reset(parent)
    return (tests_broke(*broken) if broken else fix), None


def code(command: str) -> str:
    """A command as inline code, whatever is in it."""
    command = " ".join(command.split())
    return f"`` {command} ``" if "`" in command else f"`{command}`"


def tests_broke(fix: Fix, problem: TestProblem) -> Fix:
    fence = "`" * 4
    return Fix(
        fixed=False,
        explanation=f"I tried to fix this, but {problem} with my change, so I didn't push it. "
        f"What I did: {fix.explanation} What I ran: {code(fix.test_command)}"
        "\n\n<details><summary>Output of the tests</summary>\n\n"
        f"{fence}\n{problem.output}\n{fence}\n</details>",
    )


def app_note(fix: Fix) -> str:
    """The part of a fix's explanation that belongs in a log: no output of tests."""
    return fix.explanation.partition("\n\n<details>")[0]


def cannot_push(pr: PullRequest) -> str | None:
    if not pr.is_open:
        return "it is closed"
    return "it comes from a fork" if pr.is_fork else None


@dataclass(frozen=True)
class NextSteps:
    """What happens to a review's findings: which we fix now, and who has to act on the rest."""

    fixing: frozenset[str]  # ids
    cannot: str = ""  # why we can't fix anything here, even if asked
    stopped: str = ""  # why we leave alone what the settings would have us fix

    def on(self, finding: Finding) -> str:
        if finding.id in self.fixing:
            return "**I'm fixing this now.** I'll reply here when I'm done."
        if self.cannot:
            return "**Waiting for you.** Fix it, or reply and tell me why it's fine."
        return "**Waiting for you.** Reply \"fix it\" and I'll do it, or tell me why it's fine."

    def summary(self, total: int) -> str:
        fixing = len(self.fixing)
        waiting = total - fixing
        if not waiting:
            text = "I'm fixing this now." if total == 1 else f"I'm fixing all {total} of these now."
        elif fixing:
            text = f"I'm fixing {fixing} of these now. "
            text += (
                "The other one is waiting for you."
                if waiting == 1
                else f"The other {waiting} are waiting for you."
            )
        else:
            text = "This is waiting" if total == 1 else f"These {total} are waiting"
            text += " for you."
        if self.stopped:
            text += f" {self.stopped}."
        if self.cannot:
            return f"{text} I can't push fixes to this pull request, because {self.cannot}."
        hint = "Reply to a comment to ask about it, dismiss it, or have me fix it."
        if waiting:
            hint += " Or comment `/reviewer fix` to have me fix everything that is open."
        return f"{text}\n\n<sub>{hint}</sub>"


def plan(
    findings: Sequence[Finding],
    policy: Policy,
    state: PullRequestRow,
    pr: PullRequest,
    *,
    own_work: bool,
) -> NextSteps:
    """What to fix without being asked. What we got wrong in our own changes is ours to sort
    out, however sure we are and whatever the settings say about other people's code: fixing
    starts with checking whether the problem is real. `findings` are the most serious first."""
    if problem := cannot_push(pr):
        return NextSteps(frozenset(), cannot=problem)
    chosen = [f.id for f in findings if own_work or policy.fixes(f.severity, f.confidence)]
    if chosen and own_work and state.own_rounds >= MAX_ROUNDS:
        what = f"I stopped after {MAX_ROUNDS} rounds of fixing my own changes"
        return NextSteps(frozenset(), stopped=what)
    left = max(0, MAX_AUTOMATIC_PER_PR - state.automatic_fixes)
    stopped = ""
    if len(chosen) > left:
        stopped = f"I make at most {MAX_AUTOMATIC_PER_PR} fixes without being asked on one "
        stopped += "pull request"
    elif len(chosen) > MAX_AT_ONCE:
        stopped = f"I fix at most {MAX_AT_ONCE} at once"
    return NextSteps(frozenset(chosen[: min(left, MAX_AT_ONCE)]), stopped=stopped)


def comment_of(pr: PullRequestRef, finding: FindingRow) -> CommentRef | None:
    if finding.comment_id is None:
        return None
    thread = ThreadRef(pr=pr, id=finding.thread_id) if finding.thread_id else None
    return CommentRef(pr=pr, id=finding.comment_id, thread=thread)


def outcome(
    results: list[tuple[FindingRow, Fix, Patch | None]],
    shas: list[str],
    failed: list[FindingRow],
    before: list[FindingRow],
    waiting: list[FindingRow],
) -> str:
    """The answer to whoever asked for fixes: what became of each."""
    remaining = iter(shas)
    lines = []
    for finding, fix, patch in results:
        said = app_note(fix).strip().replace("\n", "\n  ")
        did = f"fixed in {next(remaining)}" if patch else "nothing changed"
        lines.append(f"- **{finding.title}**: {did}. {said}")
    lines += [f"- **{f.title}**: I couldn't do this. My log says why." for f in failed]
    lines += [f"- **{f.title}**: was fixed already, in {f.fixed_in}." for f in before]
    count = len(shas)
    text = f"I pushed {count} commit{'' if count == 1 else 's'}." if count else "I pushed nothing."
    text += "\n\n" + "\n".join(lines)
    if count:
        text += "\n\nNow I review what I pushed, and I only write again if I find something."
    if waiting:
        text += f"\n\nThat is as much as I do at once. {len(waiting)} more are left: ask again."
    return text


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

    async def promised(self, ref: PullRequestRef) -> list[str]:
        """The ids of the findings whose comments say that we are fixing them."""
        return [f.id for f in await self._findings.of(ref) if f.promised]

    async def fix(
        self, ref: PullRequestRef, ids: list[str] | None, asked: Asked | None = None
    ) -> None:
        """Fix the findings with these ids, or every open one. Whoever asked hears what came of
        it. If nobody did, the findings' own threads do, also if nothing came of it: their
        comments say that we are fixing them."""
        try:
            said = await self._fix(ref, ids, asked)
        except Exception:
            log.exception("could not fix findings on %s#%s", ref.repo.full_name, ref.number)
            said = "Something went wrong on my side. The reviewer's log has the details."
        if asked:
            await asked.answer(self._plugins.forge, ref, said)
        else:
            await self._give_up(ref, ids or [], said)
            log.info("automatic fixes on %s#%s: %s", ref.repo.full_name, ref.number, said)

    async def _give_up(self, ref: PullRequestRef, ids: list[str], why: str) -> None:
        """Take back what we said about those of these that nobody has heard about since."""
        for finding in await self._findings.of(ref):
            if finding.id not in ids or not finding.promised:
                continue
            await self._findings.settle_promise(finding)
            if finding.status == OPEN:
                await self._reports.log(ref, f"Couldn't fix: {finding.title}. {why}")
                await self._say(ref, finding, f"{why}\n\n{NOT_FIXED}")

    async def _select(
        self, ref: PullRequestRef, ids: list[str] | None, asked: Asked | None
    ) -> tuple[list[FindingRow], list[FindingRow]]:
        """What to fix now, and what has to wait because it is too much at once."""
        found = await self._findings.of(ref)
        found.sort(key=lambda f: (-f.severity, -f.confidence))
        most = MAX_AT_ONCE
        if ids is None:
            chosen = [f for f in found if f.status == OPEN]
        elif asked:  # by name, so it doesn't matter if someone had dismissed it
            chosen = [f for f in found + await self._findings.asked_for(ref) if f.id in ids]
        else:
            chosen = [f for f in found if f.id in ids and f.promised and f.status == OPEN]
            done = (await self._findings.state(ref)).automatic_fixes
            most = max(0, min(MAX_AT_ONCE, MAX_AUTOMATIC_PER_PR - done))
        return chosen[:most], chosen[most:]

    async def _fix(self, ref: PullRequestRef, ids: list[str] | None, asked: Asked | None) -> str:
        """Returns what to tell people about it."""
        forge = self._plugins.forge
        policy = await self._settings.policy(ref.repo)
        chosen, waiting = await self._select(ref, ids, asked)
        # With a note, someone wants more than what was done.
        before = [f for f in chosen if f.status == FIXED and not (asked and asked.note)]
        chosen = [f for f in chosen if f not in before]
        if not chosen:
            if before:
                listed = "\n".join(f"- **{f.title}**: fixed in {f.fixed_in}" for f in before)
                return (
                    f"That was done already:\n\n{listed}\n\nIf something is still wrong, say what "
                    "after the name, as in `/reviewer fix T1 the total is still off`."
                )
            return "There are no open findings to fix."
        if asked is None:
            state = await self._findings.state(ref)
            count = state.automatic_fixes + len(chosen)
            await self._findings.update_state(ref, automatic_fixes=count)
        for _ in range(ATTEMPTS):
            pr = await forge.get_pull_request(ref)
            if problem := cannot_push(pr):
                return f"I can't push fixes to this pull request, because {problem}."
            results: list[tuple[FindingRow, Fix, Patch | None]] = []
            failed: list[FindingRow] = []
            async with self._environments.open(pr) as app:
                await app.start()
                for finding in chosen:
                    thread: list[ThreadComment] = []
                    if finding.thread_id:
                        thread = await forge.get_thread(ThreadRef(pr=ref, id=finding.thread_id))
                    prompt = assignment(finding, thread, asked)
                    try:
                        fix, patch = await make_fix(app, pr, policy, finding, prompt)
                    except AgentFailed as exc:  # the others may still work out
                        log.warning("could not fix finding %s: %s", finding.id, exc)
                        failed.append(finding)
                        continue
                    results.append((finding, fix, patch))
            if not results:
                return "I couldn't fix it. The reviewer's log says why."
            try:
                patches = [patch for _, _, patch in results if patch]
                commits = await forge.push(pr, patches) if patches else []
            except HeadMoved:
                log.info("%s#%s moved during fixes; starting over", ref.repo.full_name, ref.number)
                continue
            except UnsupportedOperation as exc:
                return f"I couldn't push the fixes: {exc}."
            shas = [c.sha for c in commits]
            await self._report(pr, results, shas, unprompted=asked is None)
            if asked is None:
                gone_wrong = "I couldn't fix this. The reviewer's log says why."
                await self._give_up(ref, [f.id for f in failed], gone_wrong)
                limit = "That is as many fixes as I make without being asked."
                await self._give_up(ref, [f.id for f in waiting], limit)
            return outcome(results, shas, failed, before, waiting)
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
            await self._findings.settle_promise(finding)
            # Someone who asked hears about it. Otherwise the last word was that we fix it.
            left = unprompted and not sha and not settled
            if left:
                note = f"{fix.explanation}\n\n{NOT_FIXED}"
                fix = fix.model_copy(update={"explanation": note})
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
        text = f"Fixed in {sha}. {fix.explanation}" if sha else fix.explanation
        await self._say(ref, finding, text, resolve=bool(sha or settled))

    async def _say(
        self, ref: PullRequestRef, finding: FindingRow, text: str, *, resolve: bool = False
    ) -> None:
        comment = comment_of(ref, finding)
        if comment is None:
            return
        if comment.thread is None:  # it lands among the pull request's other comments
            text = f"**{finding.title}**\n\n{text}"
        try:
            await self._plugins.forge.reply(comment, text)
            if resolve and comment.thread:
                await self._plugins.forge.resolve_thread(comment.thread)
        except PluginError as exc:
            log.warning("could not report on finding %s: %s", finding.id, exc)
