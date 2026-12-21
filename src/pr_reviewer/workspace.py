"""A sandbox with a pull request checked out and the agent installed."""

from __future__ import annotations

import base64
import logging
import shlex
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass

from pr_reviewer.domain import (
    AgentResult,
    AgentTask,
    CloneCredentials,
    ExecResult,
    PullRequest,
    Resources,
    Sandbox,
)
from pr_reviewer.plugins.interfaces import PluginError, SandboxProvider
from pr_reviewer.plugins.loader import Plugins

log = logging.getLogger(__name__)
WORKDIR = "repo"
CLONE_TIMEOUT_S = 900


class CommandFailed(Exception):
    pass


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
        raise CommandFailed(f"`{command[:200]}` exited with {code}: {out['stderr'][-1000:]}")
    return ExecResult(exit_code=0, **out)


@dataclass(frozen=True)
class Workspace:
    plugins: Plugins
    sandbox: Sandbox
    merge_base: str  # the commit that the pull request branched off from

    async def run_agent(self, task: AgentTask) -> AgentResult:
        return await self.plugins.agent.run(self.plugins.sandbox, self.sandbox, task)

    async def execute(self, command: str) -> ExecResult:
        return await execute(self.plugins.sandbox, self.sandbox, command)

    async def read_file(self, path: str) -> bytes:
        return await self.plugins.sandbox.read_file(self.sandbox, path)

    async def write_file(self, path: str, data: bytes) -> None:
        await self.plugins.sandbox.write_file(self.sandbox, path, data)


@asynccontextmanager
async def open_workspace(plugins: Plugins, pr: PullRequest) -> AsyncIterator[Workspace]:
    provider = plugins.sandbox
    sandbox = await provider.create(
        labels={"app": "pr-reviewer", "pr": f"{pr.ref.repo.full_name}#{pr.ref.number}"},
        resources=Resources(),
    )
    try:
        merge_base = await _check_out(plugins, sandbox, pr)
        for command in plugins.agent.install_commands():
            await execute(provider, sandbox, command)
        yield Workspace(plugins, sandbox, merge_base)
    finally:
        try:
            await provider.destroy(sandbox)
        except PluginError:
            # Its idle timeout is the backstop. Don't lose the work over this.
            log.exception("could not destroy sandbox %s", sandbox.id)


async def _check_out(plugins: Plugins, sandbox: Sandbox, pr: PullRequest) -> str:
    credentials = await plugins.forge.clone_credentials(pr.ref.repo)
    head, base = shlex.quote(pr.head_sha), shlex.quote(pr.base_sha)
    # The head is fetched by commit, because a fork's branch isn't in this repository.
    result = await execute(
        plugins.sandbox,
        sandbox,
        f"git clone -q --no-checkout {shlex.quote(credentials.url)} {WORKDIR} && "
        f"cd {WORKDIR} && git fetch -q origin {head} {base} && "
        f"git checkout -q -B pr {head} && git merge-base {base} {head}",
        env=git_auth(credentials),
        timeout_s=CLONE_TIMEOUT_S,
    )
    return result.stdout.strip()
