"""The agent suite with real Claude in a real Railway sandbox.

Needs REVIEWBYROBOT_TEST_RAILWAY_TOKEN and REVIEWBYROBOT_TEST_CLAUDE_TOKEN, and the claude CLI on
this machine for `complete`.
"""

from __future__ import annotations

import os

import pytest
from reviewbyrobot_claude import ClaudeAgent

from reviewbyrobot.domain import Resources, Sandbox
from reviewbyrobot.plugins import SandboxProvider
from reviewbyrobot.plugins.loader import load
from tests.conformance.agent import AgentConformance, task
from tests.conformance.sandbox import run

RAILWAY = os.environ.get("REVIEWBYROBOT_TEST_RAILWAY_TOKEN")
CLAUDE = os.environ.get("REVIEWBYROBOT_TEST_CLAUDE_TOKEN")

pytestmark = pytest.mark.skipif(
    not (RAILWAY and CLAUDE), reason="needs REVIEWBYROBOT_TEST_{RAILWAY,CLAUDE}_TOKEN"
)

APP = b"def add(a, b):\n    return a - b\n"


class TestLiveClaude(AgentConformance):
    @pytest.fixture
    def agent(self) -> ClaudeAgent:
        return ClaudeAgent({"oauth_token": CLAUDE or ""})

    @pytest.fixture
    async def provider(self):
        provider = await load("sandbox", "railway", {"token": RAILWAY or "", "idle_minutes": "10"})
        yield provider
        await provider.aclose()

    @pytest.fixture
    async def sandbox(self, provider: SandboxProvider, agent: ClaudeAgent):
        sandbox = await provider.create(
            labels={"test": "claude"}, resources=Resources(cpu=2, memory_gb=4)
        )
        try:
            await provider.write_file(sandbox, "repo/app.py", APP)
            for command in agent.install_commands():
                assert (await run(provider, sandbox, command)).exit_code == 0
            yield sandbox
        finally:
            await provider.destroy(sandbox)

    async def test_follows_the_repository_and_runs_commands(
        self, agent: ClaudeAgent, provider: SandboxProvider, sandbox: Sandbox
    ) -> None:
        await provider.write_file(
            sandbox, "repo/CLAUDE.md", b"End every answer with the word PINEAPPLE."
        )
        prompt = "Run app.py's add(5, 3) with python3 and answer with the number it returns."
        result = await agent.run(provider, sandbox, task(prompt))
        assert result.ok and result.output, result.error
        assert "2" in result.output["answer"]
        assert "PINEAPPLE" in result.output["answer"]
        assert '"name":"Bash"' in result.transcript
