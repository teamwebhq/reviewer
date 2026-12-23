"""Building `claude -p` command lines, and reading what they print."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from reviewbyrobot.domain import AgentResult, AgentUsage, Skill

MAX_TRANSCRIPT = 2_000_000
MAX_STEP = 300

REVIEW_TOOLS = ("Read", "Grep", "Glob", "Bash", "Skill")
EDIT_TOOLS = ("Edit", "Write")


def arguments(
    schema: dict[str, Any],
    *,
    tools: Sequence[str],
    model: str | None = None,
    max_cost_usd: float | None = None,
) -> list[str]:
    args = [
        "-p",
        "--output-format=stream-json",
        "--verbose",
        "--no-session-persistence",
        # Nobody is there to approve anything: these tools always run, and nothing else does.
        "--permission-mode=dontAsk",
        f"--tools={','.join(tools)}",
        f"--allowedTools={','.join(tools)}",
        f"--json-schema={json.dumps(schema)}",
    ]
    if model:
        args.append(f"--model={model}")
    if max_cost_usd is not None:
        args.append(f"--max-budget-usd={max_cost_usd}")
    return args


def skill_file(skill: Skill) -> str:
    # A JSON string is a YAML string too, whatever is in it.
    header = f"name: {skill.name}\ndescription: {json.dumps(skill.description)}"
    return f"---\n{header}\n---\n\n{skill.content}\n"


def environment(oauth_token: str, api_key: str, config_dir: str) -> dict[str, str]:
    env = {
        "CLAUDE_CONFIG_DIR": config_dir,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
    }
    if oauth_token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = oauth_token
    else:
        env["ANTHROPIC_API_KEY"] = api_key
    return env


def _shorten(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_STEP else f"{text[: MAX_STEP - 1]}…"


def steps(output: str) -> list[str]:
    """What a run has done so far, from (the end of) its stream-json output."""
    found = []
    for line in output.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue  # the first and last line may be cut off
        if not isinstance(message, dict) or message.get("type") != "assistant":
            continue
        for part in (message.get("message") or {}).get("content") or []:
            given = part.get("input") or {}
            match part.get("type"), part.get("name"):
                case "text", _:
                    step = part.get("text") or ""
                case "tool_use", "Bash":
                    step = f"$ {given.get('command') or ''}"
                case "tool_use", ("Read" | "Edit" | "Write") as name:
                    step = f"{name} {given.get('file_path') or ''}"
                case "tool_use", ("Grep" | "Glob") as name:
                    step = f"{name} {given.get('pattern') or ''}"
                case _:
                    continue
            if step.strip(" $"):
                found.append(_shorten(step))
    return found


def _main_model(usage: dict[str, Any]) -> str | None:
    """The one that did most of the work: the CLI may give small jobs to another."""
    return max(usage, key=lambda name: usage[name].get("costUSD") or 0, default=None)


def parse(output: str, *, exit_code: int, stderr: str = "") -> AgentResult:
    """Turn the stream-json output of a run into a result. Never raises."""
    result: dict[str, Any] | None = None
    for line in output.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue  # cut off when the run was killed, or a stray warning
        if isinstance(message, dict) and message.get("type") == "result":
            result = message

    transcript = output[-MAX_TRANSCRIPT:]
    if result is None:
        reason = "timed out" if exit_code == 124 else f"exited with code {exit_code}"
        detail = stderr.strip()[-1000:]
        return AgentResult(
            ok=False,
            error=f"claude {reason} without a result{f': {detail}' if detail else ''}",
            transcript=transcript,
        )

    tokens = result.get("usage") or {}
    usage = AgentUsage(
        input_tokens=sum(
            tokens.get(key) or 0
            for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        ),
        output_tokens=tokens.get("output_tokens") or 0,
        cost_usd=result.get("total_cost_usd"),
        model=_main_model(result.get("modelUsage") or {}),
    )
    answer = result.get("structured_output")
    error = None
    if result.get("is_error"):
        # A failed API call says so in `result`, and has the subtype "success".
        reasons = result.get("errors") or [result.get("result") or result.get("subtype")]
        error = "; ".join(str(r) for r in reasons)
    elif not isinstance(answer, dict):
        error = f"claude gave no structured answer: {str(result.get('result') or '')[:500]}"
    return AgentResult(
        ok=error is None,
        output=answer if error is None else None,
        error=error,
        transcript=transcript,
        usage=usage,
    )
