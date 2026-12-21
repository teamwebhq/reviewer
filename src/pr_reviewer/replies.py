"""Replies to our comments: dismiss the finding, answer a question, or fix the code."""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_reviewer.db.models import FindingRow
from pr_reviewer.domain import (
    AgentTask,
    AgentTaskKind,
    Patch,
    Permission,
    PullRequest,
    ThreadComment,
)
from pr_reviewer.events import CommentReplied
from pr_reviewer.findings import Findings
from pr_reviewer.plugins.interfaces import HeadMoved, PluginError, UnsupportedOperation
from pr_reviewer.plugins.loader import Plugins
from pr_reviewer.review_settings import Policy, ReviewSettingsStore
from pr_reviewer.workspace import WORKDIR, Workspace, open_workspace

log = logging.getLogger(__name__)
FIX_ATTEMPTS = 2  # the second is for when someone pushes while we work


class AgentFailed(Exception):
    pass


class Intent(StrEnum):
    DISMISS = "dismiss"
    FIX = "fix"
    QUESTION = "question"
    NONE = "none"


class Classification(BaseModel):
    intent: Intent
    reason: str = Field(
        default="",
        description="For dismiss: why the finding doesn't apply, in one sentence that makes sense "
        "without the conversation. Empty if they gave no reason",
    )


class Answer(BaseModel):
    answer: str = Field(description="Your reply: at most 120 words")


class Fix(BaseModel):
    fixed: bool = Field(description="Whether you changed the code as asked")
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


def classify_prompt(event: CommentReplied, finding: FindingRow, thread: list[ThreadComment]) -> str:
    return f"""\
You review pull requests. You commented on one, and {event.author} replied. What do they want from
you?

- fix: they want you to change the code. That includes agreeing to an offer to fix it ("yes",
  "go ahead"), and asking for a different fix than you suggested.
- dismiss: they say the finding is wrong, intended, or not worth fixing, and they don't ask you
  anything.
- question: they ask something, or want you to look again or think about an argument.
- none: nothing for you to do. For example thanks, "I'll fix it myself", or people talking to
  each other.

If you are unsure between fix and anything else, don't choose fix.

{conversation(finding, thread)}
The reply to classify, by {event.author}:

<reply>
{event.body}
</reply>
"""


def context(pr: PullRequest, merge_base: str, policy: Policy) -> str:
    text = f"""\
You review pull requests. This is about "{pr.title}" by {pr.author}, which is checked out in the
current directory. See its changes with `git diff {merge_base} HEAD`.
"""
    if policy.instructions:
        text += f"""
Instructions from the people who run this reviewer:

<instructions>
{policy.instructions}
</instructions>
"""
    return text


def answer_prompt(event: CommentReplied, finding: FindingRow, thread: list[ThreadComment]) -> str:
    return f"""
You made this comment, and {event.author} replied:

{conversation(finding, thread)}
Answer this reply by {event.author}:

<reply>
{event.body}
</reply>

Look at the code before you answer, and run something if that settles the matter. If they are
right and your finding was wrong, say so plainly. Don't change any files, and don't offer to do
things other than fixing this finding.

This is a comment thread, so write like a colleague would: the answer first, then only the reason
that matters most. At most 120 words, without headings, bold text or a recap of what you checked.
"""


def fix_prompt(event: CommentReplied, finding: FindingRow, thread: list[ThreadComment]) -> str:
    return f"""
You made this comment, and {event.author} asked you to fix it:

{conversation(finding, thread)}
Do what this reply by {event.author} asks. The rest of the thread is background:

<reply>
{event.body}
</reply>

Change only what this one fix needs, in the style of the code around it. Update or add a test if
the repository has tests for this code. Run the relevant tests or a quick check if you can.

Everything you leave in the working directory becomes one commit, so remove any files that don't
belong in it. Don't commit or push yourself. If the problem is already gone, or the fix would be
wrong, change nothing and explain.
"""


class Replier:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], plugins: Plugins) -> None:
        self._plugins = plugins
        self._findings = Findings(sessions)
        self._settings = ReviewSettingsStore(sessions)

    async def handle(self, event: CommentReplied) -> None:
        thread = event.comment.thread
        finding = await self._findings.in_thread(thread) if thread else None
        if finding is None:
            return  # a conversation between people
        forge = self._plugins.forge
        await forge.acknowledge(event.comment)
        try:
            await self._respond(event, finding)
        except Exception:
            # Not retried: part of it may be done already, and people can just reply again.
            log.exception("could not handle a reply on %s", event.comment.pr)
            await forge.reply(
                event.comment,
                "Something went wrong on my side, and I couldn't finish this. The reviewer's log "
                "has the details. Reply again to have me retry.",
            )

    async def _respond(self, event: CommentReplied, finding: FindingRow) -> None:
        forge = self._plugins.forge
        assert event.comment.thread
        thread = await forge.get_thread(event.comment.thread)
        wanted = Classification.model_validate(
            await self._plugins.agent.complete(
                classify_prompt(event, finding, thread), Classification.model_json_schema()
            )
        )
        log.info("reply by %s on finding %s: %s", event.author, finding.id, wanted.intent)
        permission = await forge.permission(event.comment.pr.repo, event.author)
        may_write = permission in (Permission.WRITE, Permission.ADMIN)
        match wanted.intent:
            case Intent.NONE:
                return
            case Intent.FIX if not may_write:
                await forge.reply(
                    event.comment, "Only people who can push to this repository can ask for a fix."
                )
            case Intent.FIX:
                await self._fix(event, finding, thread)
            case Intent.DISMISS if may_write:
                await self._dismiss(event, finding, wanted.reason.strip())
            case _:  # others may argue against a finding, but not dismiss it
                await self._answer(event, finding, thread)

    async def _dismiss(self, event: CommentReplied, finding: FindingRow, reason: str) -> None:
        await self._findings.dismiss(finding, reason)
        note = f" Noted for later reviews of this repository: {reason}" if reason else ""
        await self._plugins.forge.reply(event.comment, f"Dismissed.{note}")
        await self._resolve(event)
        pr = await self._plugins.forge.get_pull_request(event.comment.pr)
        if await self._findings.covers(pr):
            await self._plugins.forge.set_status(pr, await self._findings.check_status(pr.ref))

    async def _resolve(self, event: CommentReplied) -> None:
        assert event.comment.thread
        try:
            await self._plugins.forge.resolve_thread(event.comment.thread)
        except PluginError as exc:  # cosmetic: the reply says what happened
            log.warning("could not resolve a thread on %s: %s", event.comment.pr, exc)

    async def _run(
        self,
        space: Workspace,
        pr: PullRequest,
        kind: AgentTaskKind,
        prompt: str,
        schema: dict[str, Any],
    ) -> dict[str, Any]:
        policy = await self._settings.policy(pr.ref.repo)
        result = await space.run_agent(
            AgentTask(
                kind=kind,
                workdir=WORKDIR,
                prompt=context(pr, space.merge_base, policy) + prompt,
                output_schema=schema,
                skills=policy.skills,
                allow_edits=kind is AgentTaskKind.FIX,
            )
        )
        if not result.ok or result.output is None:
            raise AgentFailed(result.error or "the agent failed")
        return result.output

    async def _answer(
        self, event: CommentReplied, finding: FindingRow, thread: list[ThreadComment]
    ) -> None:
        pr = await self._plugins.forge.get_pull_request(event.comment.pr)
        async with open_workspace(self._plugins, pr) as space:
            prompt = answer_prompt(event, finding, thread)
            output = await self._run(
                space, pr, AgentTaskKind.ANSWER, prompt, Answer.model_json_schema()
            )
        await self._plugins.forge.reply(event.comment, Answer.model_validate(output).answer)

    async def _fix(
        self, event: CommentReplied, finding: FindingRow, thread: list[ThreadComment]
    ) -> None:
        forge = self._plugins.forge
        for attempt in range(1, FIX_ATTEMPTS + 1):
            pr = await forge.get_pull_request(event.comment.pr)
            problem = "it is closed" if not pr.is_open else "it comes from a fork"
            if not pr.is_open or pr.is_fork:
                await forge.reply(
                    event.comment, f"I can't push a fix to this pull request, because {problem}."
                )
                return
            fix, patch = await self._make_fix(event, finding, thread, pr)
            if patch is None:
                await forge.reply(event.comment, fix.explanation)
                return
            try:
                commit = await forge.push(pr, [patch])
                break
            except HeadMoved:
                if attempt == FIX_ATTEMPTS:
                    await forge.reply(
                        event.comment,
                        "The branch keeps moving while I work on this. Reply again when it has "
                        "settled.",
                    )
                    return
                log.info("%s moved during a fix; starting over", event.comment.pr)
            except UnsupportedOperation as exc:
                await forge.reply(event.comment, f"I couldn't push the fix: {exc}.")
                return

        # The new head gets no review of its own, so its check carries over what is known.
        covered = await self._findings.covers(pr)
        await self._findings.mark_fixed(finding, commit.sha)
        await forge.reply(event.comment, f"Fixed in {commit.sha}. {fix.explanation}")
        await self._resolve(event)
        if covered:
            head = pr.model_copy(update={"head_sha": commit.sha})
            await forge.set_status(head, await self._findings.check_status(pr.ref))

    async def _make_fix(
        self,
        event: CommentReplied,
        finding: FindingRow,
        thread: list[ThreadComment],
        pr: PullRequest,
    ) -> tuple[Fix, Patch | None]:
        async with open_workspace(self._plugins, pr) as space:
            prompt = fix_prompt(event, finding, thread)
            output = await self._run(space, pr, AgentTaskKind.FIX, prompt, Fix.model_json_schema())
            try:
                fix = Fix.model_validate(output)
            except ValidationError as exc:
                raise AgentFailed(f"the agent's answer doesn't fit the schema: {exc}") from exc
            if not fix.fixed:
                return fix, None
            message = fix.commit_message.strip() or f"Fix: {finding.title}"
            await space.write_file("message", message.encode())
            # One commit, whatever the agent did to the index or committed by itself.
            await space.execute(
                f"cd {WORKDIR} && git reset -q --soft {pr.head_sha} && git add -A && "
                "if git diff --cached --quiet; then : >../patch; else "
                "git -c user.name=reviewer -c user.email=reviewer@localhost "
                "commit -q --no-verify --no-gpg-sign -F ../message && "
                "git format-patch -1 --binary --stdout >../patch; fi"
            )
            mbox = (await space.read_file("patch")).decode(errors="surrogateescape")
        if not mbox:
            raise AgentFailed("the agent says it fixed the problem, but it changed nothing")
        return fix, Patch(message=message, mbox=mbox, finding_id=finding.id)
