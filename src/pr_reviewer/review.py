"""Reviewing a pull request: check it out in a sandbox, let the agent look, post findings."""

from __future__ import annotations

import base64
import logging
import shlex
from collections.abc import Mapping
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pr_reviewer.db.models import FindingRow, ReviewRow, utcnow
from pr_reviewer.domain import (
    AgentResult,
    AgentTask,
    AgentTaskKind,
    CheckState,
    CheckStatus,
    CloneCredentials,
    ExecResult,
    Finding,
    PullRequest,
    PullRequestRef,
    Resources,
    Sandbox,
)
from pr_reviewer.plugins.interfaces import PluginError, SandboxProvider
from pr_reviewer.plugins.loader import Plugins

log = logging.getLogger(__name__)
WORKDIR = "repo"
CLONE_TIMEOUT_S = 900


class ReviewFailed(Exception):
    pass


class ReportedFinding(BaseModel):
    """What the agent fills in. The descriptions are instructions to it."""

    file: str = Field(description="Path relative to the repository root")
    line: int = Field(ge=1, description="Line in the new version of the file")
    end_line: int | None = Field(default=None, description="Last line, if it spans several")
    severity: int = Field(ge=0, le=100, description="How much it matters. 90+: data loss, security")
    confidence: int = Field(ge=0, le=100, description="How sure you are that it is real")
    category: str = Field(description="One word, such as bug, security, performance, tests")
    title: str = Field(description="The problem in one short sentence")
    body: str = Field(description="What goes wrong and when, in a few plain sentences")
    proposed_fix: str | None = Field(default=None, description="How to fix it, in words")


class ReviewOutput(BaseModel):
    summary: str = Field(description="One or two sentences: what the PR does and your verdict")
    findings: list[ReportedFinding]


def prompt(pr: PullRequest, merge_base: str, earlier: list[FindingRow]) -> str:
    text = f"""\
Review the pull request "{pr.title}" by {pr.author}. Its branch is checked out in the current
directory. See its changes with `git diff {merge_base} HEAD`, and its commits with
`git log {merge_base}..HEAD`.

Report problems that this pull request introduces: bugs, security holes, broken edge cases,
performance traps, missing error handling that will bite. Read the surrounding code, and callers
of what changed, before you decide. Where a quick command can settle a doubt, run it.

Do not report style, naming, or anything a linter would catch. Do not report problems that were
there before. Do not praise. If something is only a possibility, say so through a low confidence.
An empty list of findings is a good answer for a good pull request.

Anchor each finding to a line that the pull request changed, where possible. Do not change any
files.

The author describes the pull request as follows:

<description>
{pr.body or "(no description)"}
</description>
"""
    if earlier:
        listed = "\n".join(f"- {f.file}:{f.line} {f.title}" for f in earlier)
        text += f"""
These were reported on earlier versions of this pull request. Do not report them again:

{listed}
"""
    return text


def git_auth(credentials: CloneCredentials) -> dict[str, str]:
    """Credentials for one git command, passed so that git doesn't save them in the clone."""
    if not credentials.token:
        return {}
    pair = f"{credentials.username or 'git'}:{credentials.token}"
    return {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.{credentials.url}.extraHeader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {base64.b64encode(pair.encode()).decode()}",
    }


async def execute(
    provider: SandboxProvider,
    sandbox: Sandbox,
    command: str,
    *,
    env: Mapping[str, str] | None = None,
    timeout_s: int = 600,
) -> ExecResult:
    """Run a command and insist that it succeeds."""
    out = {"stdout": "", "stderr": ""}
    code: int | None = None
    async for event in provider.exec(sandbox, command, env=env, timeout_s=timeout_s):
        if event.kind == "exit":
            code = event.exit_code
        else:
            out[event.kind] += event.data
    if code != 0:
        raise ReviewFailed(f"`{command[:200]}` exited with {code}: {out['stderr'][-1000:]}")
    return ExecResult(exit_code=0, **out)


class Reviewer:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], plugins: Plugins) -> None:
        self._sessions = sessions
        self._plugins = plugins

    async def review(self, ref: PullRequestRef, *, force: bool = False) -> ReviewRow | None:
        """Review the current head. Returns None if there was nothing to do: a draft, or a
        commit that has been reviewed already. `force` reviews those too."""
        forge = self._plugins.forge
        pr = await forge.get_pull_request(ref)
        if not force and (pr.is_draft or await self._reviewed(pr)):
            return None
        reported_before = bool(await self._earlier_findings(ref))
        await forge.set_status(pr, CheckStatus(state=CheckState.RUNNING, title="Reviewing"))
        try:
            row = await self._review(pr)
        except Exception as exc:
            log.warning("review of %s#%s failed: %s", ref.repo.full_name, ref.number, exc)
            await forge.set_status(
                pr,
                CheckStatus(
                    state=CheckState.NEUTRAL,
                    title="The review failed",
                    summary="Something went wrong on the reviewer's side. Its log has the details.",
                ),
            )
            raise
        if count := len(row.findings):
            title = f"{count} finding{'' if count == 1 else 's'}"
        else:
            # Earlier findings aren't repeated, and may well still be open.
            title = "No new problems" if reported_before else "No problems"
        await forge.set_status(
            pr,
            CheckStatus(
                state=CheckState.NEUTRAL if count or reported_before else CheckState.SUCCESS,
                title=title,
                summary=row.summary,
            ),
        )
        return row

    @staticmethod
    def _same_pr(ref: PullRequestRef) -> tuple:  # type: ignore[type-arg]
        return (
            ReviewRow.forge == ref.repo.forge,
            ReviewRow.repo == ref.repo.full_name,
            ReviewRow.number == ref.number,
        )

    async def _reviewed(self, pr: PullRequest) -> bool:
        async with self._sessions() as session:
            query = select(ReviewRow.id).where(
                *self._same_pr(pr.ref), ReviewRow.head_sha == pr.head_sha
            )
            return await session.scalar(query.limit(1)) is not None

    async def _earlier_findings(self, ref: PullRequestRef) -> list[FindingRow]:
        async with self._sessions() as session:
            query = select(FindingRow).join(ReviewRow).where(*self._same_pr(ref))
            return list(await session.scalars(query.order_by(FindingRow.created_at)))

    async def _review(self, pr: PullRequest) -> ReviewRow:
        result = await self._run_agent(pr)
        if not result.ok:
            raise ReviewFailed(result.error or "the agent failed")
        try:
            output = ReviewOutput.model_validate(result.output)
        except ValidationError as exc:
            raise ReviewFailed(f"the agent's answer doesn't fit the schema: {exc}") from exc

        findings = [
            Finding(id=uuid4().hex, **{**f.model_dump(), "file": f.file.removeprefix("./")})
            for f in output.findings
        ]
        findings.sort(key=lambda f: (-f.severity, -f.confidence))
        comments = await self._plugins.forge.post_review(pr, output.summary, findings)

        row = ReviewRow(
            forge=pr.ref.repo.forge,
            repo=pr.ref.repo.full_name,
            number=pr.ref.number,
            head_sha=pr.head_sha,
            summary=output.summary,
            input_tokens=result.usage.input_tokens,
            output_tokens=result.usage.output_tokens,
            cost_usd=result.usage.cost_usd,
            created_at=utcnow(),
            findings=[
                FindingRow(
                    **f.model_dump(),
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
        return row

    async def _run_agent(self, pr: PullRequest) -> AgentResult:
        provider, agent = self._plugins.sandbox, self._plugins.agent
        sandbox = await provider.create(
            labels={"app": "pr-reviewer", "pr": f"{pr.ref.repo.full_name}#{pr.ref.number}"},
            resources=Resources(),
        )
        try:
            merge_base = await self._check_out(sandbox, pr)
            for command in agent.install_commands():
                await execute(provider, sandbox, command)
            return await agent.run(
                provider,
                sandbox,
                AgentTask(
                    kind=AgentTaskKind.REVIEW,
                    workdir=WORKDIR,
                    prompt=prompt(pr, merge_base, await self._earlier_findings(pr.ref)),
                    output_schema=ReviewOutput.model_json_schema(),
                ),
            )
        finally:
            try:
                await provider.destroy(sandbox)
            except PluginError:
                # Its idle timeout is the backstop. Don't lose a review over this.
                log.exception("could not destroy sandbox %s", sandbox.id)

    async def _check_out(self, sandbox: Sandbox, pr: PullRequest) -> str:
        """Clone the PR's head into WORKDIR. Returns the commit it branched off from."""
        credentials = await self._plugins.forge.clone_credentials(pr.ref.repo)
        head, base = shlex.quote(pr.head_sha), shlex.quote(pr.base_sha)
        # The head is fetched by commit, because a fork's branch isn't in this repository.
        result = await execute(
            self._plugins.sandbox,
            sandbox,
            f"git clone -q --no-checkout {shlex.quote(credentials.url)} {WORKDIR} && "
            f"cd {WORKDIR} && git fetch -q origin {head} {base} && "
            f"git checkout -q -B pr {head} && git merge-base {base} {head}",
            env=git_auth(credentials),
            timeout_s=CLONE_TIMEOUT_S,
        )
        return result.stdout.strip()
