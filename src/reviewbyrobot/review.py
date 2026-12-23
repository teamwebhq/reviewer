"""Reviewing a pull request: check it out in a sandbox, let the agent look, post findings."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.app_check import AppCheck
from reviewbyrobot.db.models import FindingRow, ReviewRow, utcnow
from reviewbyrobot.domain import (
    AgentResult,
    AgentTask,
    AgentTaskKind,
    AgentUsage,
    CheckState,
    CheckStatus,
    Finding,
    PullRequest,
    PullRequestRef,
    ThreadRef,
)
from reviewbyrobot.environment import App, Environments
from reviewbyrobot.explain import REPORT_COMMENT, report_comment
from reviewbyrobot.findings import DISMISSED, OPEN, Findings
from reviewbyrobot.fixes import plan
from reviewbyrobot.outdated import Outdated, unless_outdated
from reviewbyrobot.plugin_settings import PluginSettings
from reviewbyrobot.plugins.interfaces import PluginError
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.reports import Reports
from reviewbyrobot.review_settings import (
    CUSTOM,
    KINDS,
    PICKINESS,
    Kind,
    Policy,
    ReviewSettingsStore,
)
from reviewbyrobot.workspace import WORKDIR

log = logging.getLogger(__name__)
MAX_LOOKS = 3


@dataclass(frozen=True)
class OwnWork:
    """What we pushed since the last review, when nothing else was."""

    since: str  # the commit that was reviewed
    solves: list[FindingRow]


class ReviewFailed(Exception):
    pass


class ReportedFinding(BaseModel):
    """What the agent fills in. The descriptions are instructions to it."""

    file: str = Field(description="Path relative to the repository root")
    line: int = Field(ge=1, description="Line in the new version of the file")
    end_line: int | None = Field(default=None, description="Last line, if it spans several")
    severity: int = Field(
        ge=0,
        le=100,
        description="How much it matters. 90: data loss or a security hole. 60: users will "
        "notice. 30: worth fixing before merging. 10: a nitpick",
    )
    confidence: int = Field(ge=0, le=100, description="How sure you are that it is real")
    category: str = Field(description="Which of the categories you were given it belongs to")
    title: str = Field(description="The problem in one short sentence")
    body: str = Field(description="What goes wrong and when, in a few plain sentences")
    proposed_fix: str | None = Field(default=None, description="How to fix it, in words")


class ReviewOutput(BaseModel):
    summary: str = Field(description="One or two sentences: what the PR does and your verdict")
    findings: list[ReportedFinding]
    fixed_earlier: list[int] = Field(
        default=[],
        description="Numbers of the earlier findings you were given that the code no longer has",
    )


HOW_TO_LOOK = """
Go through every changed function, query, condition and template, one at a time, also after you
have found something. For each, ask:

- Which values can reach it? Try missing, unknown, zero, negative, repeated and very large ones.
- For each condition: what is the rule it stands for, and does another part of the code, a comment
  or a name state that rule too? Work out the result just below, at and just above the limit, and
  compare.
- What if it runs twice, at the same time as itself or as the code next to it, or stops halfway?
- Is what it read still true when it acts on it?
- What does a person see when it refuses or fails?
"""


def output_schema(policy: Policy) -> dict[str, Any]:
    schema = ReviewOutput.model_json_schema()
    schema["$defs"]["ReportedFinding"]["properties"]["category"]["enum"] = policy.categories
    return schema


def by_status(findings: list[FindingRow], status: str) -> list[FindingRow]:
    return [f for f in findings if f.status == status]


def _because(finding: FindingRow) -> str:
    return f" (because: {finding.dismissed_because})" if finding.dismissed_because else ""


def _whole(pr: PullRequest, merge_base: str) -> str:
    return f"""\
Review the pull request "{pr.title}" by {pr.author}. Its branch is checked out in the current
directory. See its changes with `git diff {merge_base} HEAD`, and its commits with
`git log {merge_base}..HEAD`.

Report problems that this pull request introduces, of these categories only:"""


def _own(pr: PullRequest, merge_base: str, own: OwnWork) -> str:
    text = f"""\
The pull request "{pr.title}" by {pr.author} is checked out in the current directory. See all of
its changes with `git diff {merge_base} HEAD`.

It was reviewed up to commit {own.since}. The commits after that were made by an automated fixer,
and no person has looked at them. Review those as strictly as you would review anyone's. See them
with `git log -p --first-parent --remerge-diff {own.since}..HEAD`. For a merge, that shows how
its conflicts were resolved.
"""
    if own.solves:
        listed = "\n".join(
            f"- {f'{f.file}:{f.line} ' if f.file else ''}{f.title}\n  {f.body}" for f in own.solves
        )
        text += f"""
They are meant to solve the problems below, or to do what people asked for there. Check for each
that it is really done, everywhere it applies, and not just hidden. A fix often covers only the
example that the problem was described with: work out the whole rule that was broken, and test the
new code against that, not against the example. If something is still wrong, report that as a
finding.

{listed}
"""
    return (
        text
        + """
Check too that they didn't break anything else or change more than they needed to. In your
summary, still say what the pull request as a whole does, with your verdict on it as it is now.

Report problems that these commits introduce or fail to solve, of these categories only:"""
    )


def prompt(
    pr: PullRequest,
    merge_base: str,
    earlier: list[FindingRow],
    lessons: list[FindingRow],
    policy: Policy,
    about_app: str = "",
    own: OwnWork | None = None,
) -> str:
    kinds = "\n".join(f"- {k.value}: {KINDS[k].looks_for}" for k in policy.kinds)
    if CUSTOM in policy.categories:
        kinds += f"\n- {CUSTOM}: anything else that the instructions or skills below ask for"
    limits = PICKINESS[policy.pickiness]
    linter = "" if Kind.STYLE in policy.kinds else ", or anything a linter would catch"
    text = f"""\
{_own(pr, merge_base, own) if own else _whole(pr, merge_base)}

{kinds.strip()}

Read the surrounding code, and callers of what changed, before you decide. Where a quick command
can settle a doubt, run it.
{HOW_TO_LOOK}{about_app}
How picky to be: {limits.label.lower()}. {limits.description} Findings with a severity below
{limits.min_severity} or a confidence below {limits.min_confidence} will not be shown to anyone.
Rate each finding honestly rather than to pass that bar.

Do not report other categories{linter}. Do not report problems that were there before. Do not
praise. If something is only a possibility, say so through a low confidence. An empty list of
findings is a good answer for a good pull request.

Anchor each finding to a line that the pull request changed, where possible. Do not change any
files.

The author describes the pull request as follows:

<description>
{pr.body or "(no description)"}
</description>
"""
    if policy.instructions:
        text += f"""
The people who run this reviewer added these instructions. Where they differ from the above,
follow them:

<instructions>
{policy.instructions}
</instructions>
"""
    if policy.skills:
        listed = "\n".join(f"- {s.name}: {s.description}" for s in policy.skills)
        text += f"""
They also chose these skills for reviews of this repository. Load and apply each one that is
relevant to the changes:

{listed}
"""
    still_open, dismissed = by_status(earlier, OPEN), by_status(earlier, DISMISSED)
    if still_open:
        listed = "\n".join(
            f"{n}. {f.file}:{f.line} {f.title}" for n, f in enumerate(still_open, start=1)
        )
        text += f"""
You reported these on earlier versions of this pull request. Do not report them again. Check
which of them the current code no longer has, and give their numbers as fixed_earlier:

{listed}
"""
    if dismissed:
        listed = "\n".join(f"- {f.file}:{f.line} {f.title}{_because(f)}" for f in dismissed)
        text += f"""
You reported these too, and people dismissed them. Do not report them again:

{listed}
"""
    if lessons:
        listed = "\n".join(f"- {f.title}{_because(f)}" for f in lessons)
        text += f"""
People dismissed these findings on other pull requests in this repository. Do not report the same
kind of thing where the same reason applies:

{listed}
"""
    return text


def another_look(found: list[ReportedFinding]) -> str:
    listed = "\n".join(f"- {f.file}:{f.line} {f.title}\n  {f.body}" for f in found)
    return f"""
Another reviewer has been through this already and reported what is below. Reviewers miss things,
so your job is to find what this one missed. Look yourself, from the start, and give extra care to
what the list says nothing about. Report only what is new: neither the same problem in other words
nor another effect of the same cause. Your summary has to be about the pull request as a whole,
with these findings included. It replaces the other one, so don't mention the other reviewer.

{listed or "(It found nothing.)"}
"""


async def look_until_done(
    run: Callable[[str, dict[str, Any]], Awaitable[AgentResult]], prompt: str, policy: Policy
) -> tuple[ReviewOutput, AgentUsage]:
    """Have it reviewed, again and again until a look finds nothing new that is worth showing. One
    look is never thorough: the same commit gives other findings each time."""
    whole, spent = ReviewOutput(summary="", findings=[]), AgentUsage()
    for turn in range(MAX_LOOKS):
        try:
            result = await run(
                prompt + (another_look(whole.findings) if turn else ""), output_schema(policy)
            )
            spent = spent.plus(result.usage)
            if not result.ok:
                raise ReviewFailed(result.error or "the agent failed")
            try:
                output = ReviewOutput.model_validate(result.output)
            except ValidationError as exc:
                raise ReviewFailed(f"the agent's answer doesn't fit the schema: {exc}") from exc
        except (ReviewFailed, PluginError) as exc:
            if not turn:
                raise
            log.warning("look %d failed; keeping what the others found: %s", turn + 1, exc)
            break
        whole = ReviewOutput(
            summary=output.summary,
            findings=whole.findings + output.findings,
            fixed_earlier=sorted({*whole.fixed_earlier, *output.fixed_earlier}),
        )
        if turn and not any(policy.wants(f) for f in output.findings):
            break
    return whole, spent


class Reviewer:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        plugins: Plugins,
        public_url: str | None = None,
        saved: PluginSettings | None = None,
    ) -> None:
        self._environments = Environments(sessions, plugins, saved)
        self._app_check = AppCheck(sessions, plugins, public_url)
        self._sessions = sessions
        self._plugins = plugins
        self._findings = Findings(sessions)
        self._reports = Reports(sessions)
        self._settings = ReviewSettingsStore(sessions)

    async def review(self, ref: PullRequestRef, *, force: bool = False) -> ReviewRow | None:
        """Review the current head, and start again if somebody pushes meanwhile. Returns None if
        there was nothing to do: a draft, or a commit that has been reviewed already. `force`
        reviews those too. Where only our own commits are new, just those are reviewed, unless
        forced."""
        while True:
            try:
                return await self._review_head(ref, force=force)
            except Outdated as exc:
                # The push asks for a review too. That will find that this did it.
                log.info("%s#%s moved on to %s", ref.repo.full_name, ref.number, exc)

    async def _review_head(self, ref: PullRequestRef, *, force: bool) -> ReviewRow | None:
        forge = self._plugins.forge
        pr = await forge.get_pull_request(ref)
        since = None if force else await self._findings.last_reviewed(pr)
        if since == pr.head_sha or (pr.is_draft and not since and not force):
            return None
        await self._reports.introduce(pr)
        await self._reports.log(ref, f"Started reviewing {pr.head_sha[:7]}")
        await forge.set_status(pr, CheckStatus(state=CheckState.RUNNING, title="Reviewing"))
        head = f"`{pr.head_sha[:7]}`"
        await self._tell(ref, f"⏳ **I'm reviewing this again**, now at {head}.")
        try:
            row = await self._review(pr, since)
        except Outdated:
            await self._reports.log(ref, f"Stopped reviewing {pr.head_sha[:7]}: somebody pushed")
            await forge.set_status(
                pr, CheckStatus(state=CheckState.NEUTRAL, title="Stopped: there is a newer commit")
            )
            raise
        except Exception as exc:
            log.warning("review of %s#%s failed: %s", ref.repo.full_name, ref.number, exc)
            await self._reports.log(ref, f"The review of {pr.head_sha[:7]} failed")
            await self._tell(
                ref, f"I couldn't review {head}. The report is about an earlier version."
            )
            await forge.set_status(
                pr,
                CheckStatus(
                    state=CheckState.NEUTRAL,
                    title="The review failed",
                    summary="Something went wrong on the reviewer's side. Its log has the details.",
                ),
            )
            raise
        await forge.set_status(pr, await self._findings.check_status(ref, row.summary))
        await self._tell(ref, f"Last reviewed at {head}.")
        return row

    async def _tell(self, ref: PullRequestRef, news: str) -> None:
        """Say how a later review is going, in the comment that has the report's address. It is
        edited, so nobody is notified. Before the report is ready there is no such comment."""
        url = await self._reports.url(ref)
        if not url or not (await self._findings.state(ref)).report_comment:
            return
        try:
            await self._plugins.forge.comment(
                ref, report_comment(url, news), sticky_key=REPORT_COMMENT
            )
        except PluginError as exc:  # the review matters more
            log.warning("could not update the comment on %s: %s", ref, exc)

    async def _review(self, pr: PullRequest, since: str | None) -> ReviewRow:
        policy = await self._settings.policy(pr.ref.repo)
        earlier = await self._findings.of(pr.ref)
        asked_for = await self._findings.asked_for(pr.ref)
        output, usage = await self._run_agent(pr, policy, earlier, asked_for, since)
        findings = [
            Finding(id=uuid4().hex, **{**f.model_dump(), "file": f.file.removeprefix("./")})
            for f in output.findings
        ]
        reported = len(findings)
        findings = [f for f in findings if policy.wants(f)]
        if reported > len(findings):
            log.info(
                "%s#%s: left out %d of %d findings, which the settings rule out",
                pr.ref.repo.full_name,
                pr.ref.number,
                reported - len(findings),
                reported,
            )
        findings.sort(key=lambda f: (-f.severity, -f.confidence))
        # Decided before anything is posted, so that the comments can say it.
        state = await self._findings.state(pr.ref)
        steps = plan(findings, policy, state, pr, own_work=since is not None)
        if steps.stopped:
            await self._reports.log(pr.ref, steps.stopped)
        findings = [f.model_copy(update={"next_step": steps.on(f)}) for f in findings]
        summary = output.summary
        if findings:
            summary += f"\n\n{steps.summary(len(findings))}"
        comments = {}
        if findings or not since:  # that our own work is fine is no news
            comments = await self._plugins.forge.post_review(pr, summary, findings)

        row = ReviewRow(
            forge=pr.ref.repo.forge,
            repo=pr.ref.repo.full_name,
            number=pr.ref.number,
            head_sha=pr.head_sha,
            own_work=since is not None,
            summary=output.summary,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_usd=usage.cost_usd,
            model=usage.model,
            created_at=utcnow(),
            findings=[
                FindingRow(
                    **f.model_dump(exclude={"next_step"}),
                    promised=f.id in steps.fixing,
                    comment_id=comments[f.id].id if f.id in comments else None,
                    thread_id=thread.id
                    if f.id in comments and (thread := comments[f.id].thread)
                    else None,
                    created_at=utcnow(),
                )
                for f in findings
            ],
        )
        async with self._sessions.begin() as session:
            session.add(row)
        count = len(findings)
        found = f"{count} finding{'' if count == 1 else 's'}" if count else "nothing to report"
        what = "my own changes up to " if since else ""
        by = f" with {usage.model}" if usage.model else ""
        await self._reports.log(pr.ref, f"Reviewed {what}{pr.head_sha[:7]}{by}: {found}")
        if not since:
            await self._findings.update_state(pr.ref, own_rounds=0)
        still_open = by_status(earlier, OPEN)
        numbers = set(output.fixed_earlier)
        await self._settle_fixed(pr, [f for n, f in enumerate(still_open, 1) if n in numbers])
        return row

    async def _run_agent(
        self,
        pr: PullRequest,
        policy: Policy,
        earlier: list[FindingRow],
        asked_for: list[FindingRow],
        since: str | None,
    ) -> tuple[ReviewOutput, AgentUsage]:
        learned = await self._findings.lessons(pr.ref.repo, besides=pr.ref.number)
        lessons = [finding for finding, _ in learned]
        async with self._environments.open(pr) as app:
            # Not while it is being set up: that serves every pull request.
            work = self._look(app, pr, policy, earlier, asked_for, lessons, since)
            return await unless_outdated(self._plugins.forge, pr, work)

    async def _look(
        self,
        app: App,
        pr: PullRequest,
        policy: Policy,
        earlier: list[FindingRow],
        asked_for: list[FindingRow],
        lessons: list[FindingRow],
        since: str | None,
    ) -> tuple[ReviewOutput, AgentUsage]:
        look = await self._app_check.look_and_report(app, pr)
        about_app = app.for_agent() + look.for_agent()
        space = app.space
        own = None
        if since:
            listed = await space.execute(f"cd {WORKDIR} && git rev-list {since}..HEAD")
            commits = set(listed.stdout.split())
            own = OwnWork(since, [f for f in earlier + asked_for if f.fixed_in in commits])

        async def run(text: str, schema: dict[str, Any]) -> AgentResult:
            return await space.run_agent(
                AgentTask(
                    kind=AgentTaskKind.REVIEW,
                    workdir=WORKDIR,
                    prompt=text,
                    output_schema=schema,
                    skills=policy.skills,
                )
            )

        text = prompt(pr, space.merge_base, earlier, lessons, policy, about_app, own)
        return await look_until_done(run, text, policy)

    async def _settle_fixed(self, pr: PullRequest, fixed: list[FindingRow]) -> None:
        for finding in fixed:
            await self._findings.mark_fixed(finding, pr.head_sha)
            if finding.thread_id:
                try:
                    await self._plugins.forge.resolve_thread(
                        ThreadRef(pr=pr.ref, id=finding.thread_id)
                    )
                except PluginError as exc:
                    log.warning("could not resolve thread %s: %s", finding.thread_id, exc)
