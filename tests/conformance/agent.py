from __future__ import annotations

from typing import Any

from reviewbyrobot.domain import AgentTask, AgentTaskKind, Sandbox
from reviewbyrobot.plugins import Agent, SandboxProvider

ANSWER: dict[str, Any] = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}


def task(prompt: str, **extra: Any) -> AgentTask:
    values = {"kind": AgentTaskKind.REVIEW, "output_schema": ANSWER, "timeout_s": 300, **extra}
    return AgentTask(workdir="repo", prompt=prompt, **values)


class AgentConformance:
    """Requires fixtures `agent`, `provider` (a SandboxProvider) and `sandbox`: a sandbox with
    the agent installed and an `app.py` in `repo`, whose function `add` subtracts."""

    async def test_implements_interface(self, agent: Agent) -> None:
        assert isinstance(agent, Agent)
        assert isinstance(agent.capabilities, frozenset)
        assert all(isinstance(c, str) for c in agent.install_commands())

    async def test_reads_the_repository_and_answers_in_the_schema(
        self, agent: Agent, provider: SandboxProvider, sandbox: Sandbox
    ) -> None:
        prompt = "Read app.py. Which arithmetic operator does the function add use? Name it."
        result = await agent.run(provider, sandbox, task(prompt))
        assert result.ok, result.error
        assert result.output and set(result.output) == {"answer"}
        assert result.usage.output_tokens > 0
        assert result.transcript

    async def test_edits_files(
        self, agent: Agent, provider: SandboxProvider, sandbox: Sandbox
    ) -> None:
        prompt = "The function add in app.py subtracts. Edit the file so that it adds."
        fix = task(prompt, kind=AgentTaskKind.FIX, allow_edits=True)
        result = await agent.run(provider, sandbox, fix)
        assert result.ok, result.error
        assert b"a + b" in await provider.read_file(sandbox, "repo/app.py")

    async def test_failure_is_a_result_not_an_exception(
        self, agent: Agent, provider: SandboxProvider, sandbox: Sandbox
    ) -> None:
        broken = task("hi").model_copy(update={"workdir": "does-not-exist"})
        result = await agent.run(provider, sandbox, broken)
        assert not result.ok
        assert result.error and result.output is None

    async def test_complete(self, agent: Agent) -> None:
        result = await agent.complete("What is the capital of France?", ANSWER)
        assert set(result) == {"answer"}
