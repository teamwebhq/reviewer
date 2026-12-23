from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml
from reviewbyrobot_claude import ClaudeAgent
from reviewbyrobot_claude.agent import DEFAULT_MODEL
from reviewbyrobot_claude.cli import parse

from reviewbyrobot.domain import AgentResult, Resources, Sandbox, Skill
from reviewbyrobot.plugins import PluginError
from reviewbyrobot.plugins.fakes import FakeSandboxProvider
from reviewbyrobot.plugins.loader import load
from tests.conformance.agent import ANSWER, AgentConformance, task

APP = b"def add(a, b):\n    return a - b\n"
TOKEN = "sk-ant-oat01-secret"


@pytest.fixture
def fake_cli(tmp_path: Path) -> Path:
    path = tmp_path / "bin" / "claude"
    path.parent.mkdir()
    source = Path(__file__).with_name("fake_claude.py").read_text()
    path.write_text(source.replace("#!/usr/bin/env python3", f"#!{sys.executable}", 1))
    path.chmod(0o755)
    return path


@pytest.fixture
def agent(fake_cli: Path) -> ClaudeAgent:
    return ClaudeAgent({"oauth_token": TOKEN, "cli_path": str(fake_cli)})


@pytest.fixture
async def provider(tmp_path: Path, fake_cli: Path, monkeypatch: pytest.MonkeyPatch):
    # The fake sandbox runs commands on this machine: make sure they find the fake CLI only.
    monkeypatch.setattr(
        "reviewbyrobot_claude.agent.PATH_PREFIX", f'export PATH="{fake_cli.parent}:/usr/bin:/bin"'
    )
    return FakeSandboxProvider({"root": str(tmp_path / "sandboxes")})


@pytest.fixture
async def sandbox(provider: FakeSandboxProvider) -> Sandbox:
    sandbox = await provider.create(labels={}, resources=Resources())
    await provider.write_file(sandbox, "repo/app.py", APP)
    return sandbox


class TestClaudeConformance(AgentConformance):
    """The shared agent suite, with a stand-in for the CLI."""


def init(result: AgentResult) -> dict:
    return json.loads(result.transcript.splitlines()[0])


async def test_is_registered_and_needs_a_credential(
    provider: FakeSandboxProvider, sandbox: Sandbox
) -> None:
    agent = await load("agent", "claude")
    with pytest.raises(PluginError, match="no credential"):
        await agent.run(provider, sandbox, task("hi"))
    with pytest.raises(PluginError, match="no credential"):
        await agent.complete("hi", ANSWER)


async def test_review_gets_a_shell_but_no_edit_tools(
    agent: ClaudeAgent, provider: FakeSandboxProvider, sandbox: Sandbox
) -> None:
    args = init(await agent.run(provider, sandbox, task("hi")))["args"]
    assert args["--tools"] == "Read,Grep,Glob,Bash,Skill"
    assert args["--model"] == DEFAULT_MODEL and "--max-budget-usd" not in args


async def test_skills_are_where_claude_looks(
    agent: ClaudeAgent, provider: FakeSandboxProvider, sandbox: Sandbox
) -> None:
    skill = Skill(
        name="migrations",
        description='Use for: "schema" changes',
        content="Be careful.",
        files={"bin/check.sh": b"#!/bin/sh\n", "notes.md": b"x"},
    )
    await agent.run(provider, sandbox, task("hi").model_copy(update={"skills": [skill]}))
    find = "cat .agent/*/config/skills/migrations/SKILL.md"
    text = "".join([e.data async for e in provider.exec(sandbox, find)])
    _, header, content = text.split("---\n")
    assert yaml.safe_load(header) == {"name": skill.name, "description": skill.description}
    assert content.strip() == "Be careful."
    find = "cd .agent/*/config/skills/migrations && find . -type f -perm -u+x"
    text = "".join([e.data async for e in provider.exec(sandbox, find)])
    assert text.split() == ["./bin/check.sh"]


async def test_task_settings_reach_the_cli(
    fake_cli: Path, provider: FakeSandboxProvider, sandbox: Sandbox
) -> None:
    agent = ClaudeAgent({"api_key": "sk-ant-api", "model": "sonnet"})
    result = await agent.run(provider, sandbox, task("hi"))
    assert result.usage.model == "sonnet"
    first = init(result)
    assert first["args"]["--model"] == "sonnet"
    assert "ANTHROPIC_API_KEY" in first["env"]
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in first["env"]
    second = init(await agent.run(provider, sandbox, task("hi", model="opus", max_cost_usd=1.5)))
    assert second["args"]["--model"] == "opus"
    assert second["args"]["--max-budget-usd"] == "1.5"


@pytest.mark.parametrize(
    ("prompt", "error"),
    [
        ("CRASH", "exited with code 1 without a result: something broke"),
        ("BUDGET", "Reached maximum budget"),
        ("AUTH", "401"),
        ("REFUSE", "no structured answer: I'd rather not"),
        ("SLEEP", "timed out"),
    ],
)
async def test_failures(
    agent: ClaudeAgent,
    provider: FakeSandboxProvider,
    sandbox: Sandbox,
    prompt: str,
    error: str,
) -> None:
    result = await agent.run(provider, sandbox, task(prompt, timeout_s=2))
    assert not result.ok and result.output is None
    assert result.error and error in result.error
    assert TOKEN not in result.model_dump_json()
    if prompt != "SLEEP":
        with pytest.raises(PluginError):
            await agent.complete(prompt, ANSWER)


async def test_credential_is_redacted_from_answers(
    agent: ClaudeAgent, provider: FakeSandboxProvider, sandbox: Sandbox
) -> None:
    result = await agent.run(provider, sandbox, task("LEAK"))
    assert result.output == {"answer": "the token is [redacted]"}
    assert TOKEN not in result.model_dump_json()
    assert await agent.complete("LEAK", ANSWER) == result.output


async def test_awkward_prompts_arrive_intact(
    agent: ClaudeAgent, provider: FakeSandboxProvider, sandbox: Sandbox
) -> None:
    result = await agent.run(provider, sandbox, task("$(touch pwned) `id` ' \" é\n" * 50_000))
    assert result.ok
    with pytest.raises(PluginError):
        await provider.read_file(sandbox, "repo/pwned")


async def test_missing_cli_is_explained() -> None:
    agent = ClaudeAgent({"oauth_token": TOKEN, "cli_path": "/nowhere/claude"})
    with pytest.raises(PluginError, match="not installed"):
        await agent.complete("hi", ANSWER)


def test_parse_ignores_noise() -> None:
    good = json.dumps({"type": "result", "structured_output": {"answer": "x"}})
    result = parse(f'warning\n[1]\n{good}\n{{"type": "resu', exit_code=0)
    assert result.ok and result.output == {"answer": "x"}


async def test_tells_what_it_is_doing(agent: ClaudeAgent, provider, sandbox: Sandbox) -> None:
    assert await agent.activity(provider, sandbox) == []
    said = [
        {"type": "text", "text": "I start\nthe database."},
        {"type": "tool_use", "name": "Bash", "input": {"command": f"login {TOKEN}"}},
        {"type": "tool_use", "name": "Read", "input": {"file_path": "a.py"}},
        {"type": "tool_use", "name": "StructuredOutput", "input": {"answer": 1}},
        {"type": "tool_use", "name": "Bash", "input": {"command": "x" * 999}},
    ]
    lines = [{"type": "assistant", "message": {"content": [part]}} for part in said]
    lines.insert(1, {"type": "user", "message": {"content": "a long log"}})
    text = "\n".join(json.dumps(line, separators=(",", ":")) for line in lines)
    await provider.write_file(sandbox, ".agent/one/output", f'{text}\n{{"type":"assis'.encode())
    steps = await agent.activity(provider, sandbox)
    assert steps[:3] == ["I start the database.", "$ login [redacted]", "Read a.py"]
    assert len(steps) == 4 and len(steps[3]) == 300
