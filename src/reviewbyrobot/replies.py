"""Replies to our comments: dismiss the finding, answer a question, or fix the code."""

from __future__ import annotations

import logging
from enum import StrEnum

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.db.models import FindingRow
from reviewbyrobot.domain import (
    AgentTaskKind,
    Permission,
    ThreadComment,
)
from reviewbyrobot.environment import Environments
from reviewbyrobot.events import CommentReplied
from reviewbyrobot.findings import Findings
from reviewbyrobot.fixes import ATTEMPTS, app_note, cannot_push, conversation, make_fix, run_task
from reviewbyrobot.plugin_settings import PluginSettings
from reviewbyrobot.plugins.interfaces import HeadMoved, PluginError, UnsupportedOperation
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.reports import Reports
from reviewbyrobot.review_settings import ReviewSettingsStore

log = logging.getLogger(__name__)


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
"""


class Replier:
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

    async def acknowledge(self, event: CommentReplied) -> None:
        """Show that we saw it, because handling it may have to wait for other work."""
        thread = event.comment.thread
        if thread and await self._findings.in_thread(thread):
            await self._plugins.forge.acknowledge(event.comment)

    async def handle(self, event: CommentReplied) -> None:
        thread = event.comment.thread
        finding = await self._findings.in_thread(thread) if thread else None
        if finding is None:
            return  # a conversation between people
        forge = self._plugins.forge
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
        said = f"{event.author} dismissed: {finding.title}."
        await self._reports.log(event.comment.pr, f"{said} {reason}".strip())
        note = f" Noted for later reviews of this repository: {reason}" if reason else ""
        await self._plugins.forge.reply(event.comment, f"Dismissed.{note}")
        await self._resolve(event)
        pr = await self._plugins.forge.get_pull_request(event.comment.pr)
        if await self._findings.last_reviewed(pr) == pr.head_sha:
            await self._plugins.forge.set_status(pr, await self._findings.check_status(pr.ref))

    async def _resolve(self, event: CommentReplied) -> None:
        assert event.comment.thread
        try:
            await self._plugins.forge.resolve_thread(event.comment.thread)
        except PluginError as exc:  # cosmetic: the reply says what happened
            log.warning("could not resolve a thread on %s: %s", event.comment.pr, exc)

    async def _answer(
        self, event: CommentReplied, finding: FindingRow, thread: list[ThreadComment]
    ) -> None:
        pr = await self._plugins.forge.get_pull_request(event.comment.pr)
        async with self._environments.open(pr) as app:
            prompt = answer_prompt(event, finding, thread)
            policy = await self._settings.policy(pr.ref.repo)
            output = await run_task(
                app, pr, policy, AgentTaskKind.ANSWER, prompt, Answer.model_json_schema()
            )
        await self._plugins.forge.reply(event.comment, Answer.model_validate(output).answer)
        said = f"Answered {event.author} about: {finding.title}"
        await self._reports.log(event.comment.pr, said)

    async def _fix(
        self, event: CommentReplied, finding: FindingRow, thread: list[ThreadComment]
    ) -> None:
        forge = self._plugins.forge
        for attempt in range(1, ATTEMPTS + 1):
            pr = await forge.get_pull_request(event.comment.pr)
            if problem := cannot_push(pr):
                await forge.reply(
                    event.comment, f"I can't push a fix to this pull request, because {problem}."
                )
                return
            policy = await self._settings.policy(pr.ref.repo)
            async with self._environments.open(pr) as app:
                await app.start()
                prompt = fix_prompt(event, finding, thread)
                fix, patch = await make_fix(app, pr, policy, finding, prompt)
            if patch is None:
                await forge.reply(event.comment, fix.explanation)
                return
            try:
                [commit] = await forge.push(pr, [patch])
                break
            except HeadMoved:
                if attempt == ATTEMPTS:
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

        await self._findings.mark_fixed(finding, commit.sha)
        did = f"Fixed in {commit.sha[:7]}, as {event.author} asked: {finding.title}."
        await self._reports.log(event.comment.pr, f"{did} {app_note(fix)}")
        await self._findings.pushed(forge, pr, commit.sha)
        await forge.reply(event.comment, f"Fixed in {commit.sha}. {fix.explanation}")
        await self._resolve(event)
