"""The Agent interface, implemented with the Claude Code CLI."""

from __future__ import annotations

import asyncio
import os
import shlex
import tempfile
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from reviewbyrobot.domain import AgentResult, AgentTask, Sandbox, SetupField, SetupStep
from reviewbyrobot.plugins import Capability, PluginError, SandboxProvider
from reviewbyrobot_claude import cli

# Fixed, because the default of the CLI depends on its version and the subscription.
DEFAULT_MODEL = "claude-opus-5-6"
COMPLETE_TIMEOUT_S = 180
# Where the official installer puts the CLI. A sandbox image may have it elsewhere on the PATH.
PATH_PREFIX = 'export PATH="$PATH:$HOME/.local/bin"'


class ClaudeAgent:
    name = "claude"
    capabilities = frozenset({Capability.STRUCTURED_OUTPUT})

    def __init__(self, options: Mapping[str, str] | None = None) -> None:
        options = options or {}
        self._oauth_token = options.get("oauth_token", "").strip()
        self._api_key = options.get("api_key", "").strip()
        self._model = options.get("model", "").strip() or DEFAULT_MODEL
        # For `complete`, which runs in the control plane.
        self._cli_path = options.get("cli_path") or "claude"

    def setup_steps(self) -> list[SetupStep]:
        return [
            SetupStep(
                id="claude-credential",
                title="Claude credential (one of the two)",
                fields=[
                    SetupField(
                        name="oauth_token",
                        label="Long-lived token",
                        required=False,
                        help="Uses your Claude subscription. Run `claude setup-token` and paste "
                        "what it prints. If both are set, this one is used.",
                        help_url="https://code.claude.com/docs/en/authentication",
                    ),
                    SetupField(
                        name="api_key",
                        label="API key",
                        required=False,
                        help="Billed per use.",
                        help_url="https://platform.claude.com/settings/keys",
                    ),
                ],
            ),
            SetupStep(
                id="claude-model",
                title="Claude model",
                fields=[
                    SetupField(
                        name="model",
                        label="Model",
                        secret=False,
                        required=False,
                        help=f"For example `sonnet`, which costs less. Leave empty for "
                        f"`{DEFAULT_MODEL}`.",
                    )
                ],
            ),
        ]

    async def aclose(self) -> None:
        return None

    def install_commands(self) -> list[str]:
        return [
            f"{PATH_PREFIX}; command -v claude >/dev/null || "
            "{ curl -fsSL https://claude.ai/install.sh -o /tmp/install-claude.sh && "
            "bash /tmp/install-claude.sh; }"
        ]

    def _require_credential(self) -> None:
        if not (self._oauth_token or self._api_key):
            raise PluginError("Claude has no credential yet: open /setup")

    def _redact(self, text: str) -> str:
        for secret in (self._oauth_token, self._api_key):
            if secret:
                text = text.replace(secret, "[redacted]")
        return text

    def _clean(self, result: AgentResult) -> AgentResult:
        """Output ends up in comments and logs. A test that prints its environment, say, must
        not publish the credential."""
        return AgentResult.model_validate_json(self._redact(result.model_dump_json()))

    async def run(
        self, sandboxes: SandboxProvider, sandbox: Sandbox, task: AgentTask
    ) -> AgentResult:
        self._require_credential()
        # Relative to the sandbox's default directory, and outside the task's own directory, so
        # that these files can't end up in a commit.
        files = f".agent/{uuid4().hex}"
        await sandboxes.write_file(sandbox, f"{files}/prompt", task.prompt.encode())
        for skill in task.skills:
            folder = f"{files}/config/skills/{skill.name}"
            await sandboxes.write_file(
                sandbox, f"{folder}/SKILL.md", cli.skill_file(skill).encode()
            )
            for path, content in skill.files.items():
                await sandboxes.write_file(sandbox, f"{folder}/{path}", content)
        args = cli.arguments(
            task.output_schema,
            tools=(*cli.REVIEW_TOOLS, *cli.EDIT_TOOLS) if task.allow_edits else cli.REVIEW_TOOLS,
            model=task.model or self._model,
            max_cost_usd=task.max_cost_usd,
        )
        # The output goes to a file, because a sandbox may drop part of a long stream.
        command = (
            f"{PATH_PREFIX}; files=$PWD/{files}; "
            'mkdir -p "$files/config/skills"; '
            # Writing a file loses the mode that made a skill's script executable.
            'find "$files/config/skills" -type f -exec sh -c '
            '\'for f; do head -c 2 "$f" | grep -q "^#!" && chmod +x "$f"; done\' _ {} +; '
            'export CLAUDE_CONFIG_DIR="$files/config"; '
            f"cd {shlex.quote(task.workdir)} && "
            f'claude {shlex.join(args)} <"$files/prompt" >"$files/output" 2>"$files/errors"'
        )
        env = cli.environment(self._oauth_token, self._api_key, config_dir="")
        del env["CLAUDE_CONFIG_DIR"]  # the command sets it, as only the sandbox knows its path
        exit_code, stderr = 1, ""
        async for event in sandboxes.exec(sandbox, command, env=env, timeout_s=task.timeout_s):
            if event.kind == "exit":
                exit_code = event.exit_code if event.exit_code is not None else 1
            else:
                stderr += event.data

        async def read(name: str) -> str:
            try:
                data = await sandboxes.read_file(sandbox, f"{files}/{name}")
            except PluginError:
                return ""  # it never got that far
            return data.decode(errors="replace")

        output, errors = await read("output"), await read("errors")
        return self._clean(cli.parse(output, exit_code=exit_code, stderr=stderr + errors))

    async def activity(self, sandboxes: SandboxProvider, sandbox: Sandbox) -> list[str]:
        # Only what the agent says and does. What its commands print can be very long.
        command = (
            "latest=$(ls -t .agent/*/output 2>/dev/null | head -n 1); "
            '[ -z "$latest" ] || grep \'"type":"assistant"\' "$latest" | tail -n 30 | '
            "tail -c 200000"
        )
        output = ""
        async for event in sandboxes.exec(sandbox, command, timeout_s=30):
            if event.kind == "stdout":
                output += event.data
        # Before a step is shortened, which could cut a credential in two.
        return cli.steps(self._redact(output))

    async def complete(self, prompt: str, output_schema: dict[str, Any]) -> dict[str, Any]:
        self._require_credential()
        args = cli.arguments(output_schema, tools=(), model=self._model)
        with tempfile.TemporaryDirectory(prefix="reviewbyrobot-claude-") as tmp:
            env = {
                # Only what the CLI needs: this process's environment has our other secrets.
                **{k: os.environ[k] for k in ("PATH", "LANG", "TMPDIR") if k in os.environ},
                "HOME": tmp,
                **cli.environment(self._oauth_token, self._api_key, f"{tmp}/config"),
            }
            try:
                proc = await asyncio.create_subprocess_exec(
                    self._cli_path,
                    *args,
                    cwd=tmp,
                    env=env,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except FileNotFoundError:
                raise PluginError("the claude CLI is not installed next to the reviewer") from None
            try:
                async with asyncio.timeout(COMPLETE_TIMEOUT_S):
                    out, err = await proc.communicate(prompt.encode())
            except TimeoutError:
                raise PluginError(f"claude timed out after {COMPLETE_TIMEOUT_S} s") from None
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        result = self._clean(
            cli.parse(
                out.decode(errors="replace"),
                exit_code=proc.returncode or 0,
                stderr=err.decode(errors="replace"),
            )
        )
        if result.output is None:
            raise PluginError(result.error or "claude failed")
        return result.output
