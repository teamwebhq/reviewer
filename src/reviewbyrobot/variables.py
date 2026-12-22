"""Variables for the app under review, such as test credentials. Set per repository in the web
view, encrypted at rest, and never shown again."""

from __future__ import annotations

import hashlib
import re
import shlex
from collections.abc import Mapping
from datetime import datetime
from io import StringIO
from typing import Any

from dotenv.parser import parse_stream

from reviewbyrobot.domain import RepoRef
from reviewbyrobot.plugin_settings import PluginSettings

KIND = "variables"
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PLAIN = re.compile(r"[\w@%+=:,./-]*", re.ASCII)
# Shorter values, such as "true" or "3306", are no secrets, and hiding them would garble text.
MIN_HIDDEN = 8


class InvalidVariables(Exception):
    pass


def parse_env(text: str) -> dict[str, str]:
    """Read what people paste from a `.env` file. Errors name the line, never its content."""
    found: dict[str, str] = {}
    for binding in parse_stream(StringIO(text)):
        line = binding.original.line
        if binding.error or (binding.key is not None and binding.value is None):
            raise InvalidVariables(f"Line {line} isn't of the form NAME=value.")
        if binding.key is None:  # empty, or a comment
            continue
        if not _NAME.fullmatch(binding.key):
            raise InvalidVariables(
                f"The name on line {line} may only have letters, digits and underscores."
            )
        found[binding.key] = binding.value or ""
    if not found:
        raise InvalidVariables("Enter at least one line of the form NAME=value.")
    return found


def env_file(variables: Mapping[str, str]) -> str:
    """For Docker Compose and the dotenv libraries."""
    lines = []
    for name, value in variables.items():
        if not _PLAIN.fullmatch(value):
            value = "'" + value.replace("'", "\\'") + "'"
        lines.append(f"{name}={value}\n")
    return "".join(lines)


def shell_file(variables: Mapping[str, str]) -> str:
    return "".join(f"export {name}={shlex.quote(value)}\n" for name, value in variables.items())


def _hidden(variables: Mapping[str, str]) -> list[tuple[str, str]]:
    """What must not get out, longest first. Line by line, because a value with several may turn
    up indented or cut off."""
    parts = {
        (name, line.strip())
        for name, value in variables.items()
        for line in value.splitlines()
        if len(line.strip()) >= MIN_HIDDEN
    }
    return sorted(parts, key=lambda part: (-len(part[1]), part))


def redact(data: Any, variables: Mapping[str, str]) -> Any:
    """Replace values by their names, in text and in what holds text."""
    if not variables:
        return data
    if isinstance(data, str):
        for name, part in _hidden(variables):
            data = data.replace(part, f"[{name}]")
        return data
    if isinstance(data, dict):
        return {redact(k, variables): redact(v, variables) for k, v in data.items()}
    if isinstance(data, list):
        return [redact(item, variables) for item in data]
    return data


def added_values(diff: str, variables: Mapping[str, str]) -> list[tuple[str, str]]:
    """The values that a diff adds, with their names."""
    added = "\n".join(line[1:] for line in diff.splitlines() if line.startswith("+"))
    return [(name, part) for name, part in _hidden(variables) if part in added]


class Variables:
    def __init__(self, store: PluginSettings | None) -> None:
        self._store = store

    @staticmethod
    def _scope(repo: RepoRef) -> str:
        return f"{repo.forge}:{repo.full_name}".lower()

    async def of(self, repo: RepoRef) -> dict[str, str]:
        return await self._store.get(KIND, self._scope(repo)) if self._store else {}

    async def saved(self, repo: RepoRef) -> dict[str, datetime]:
        """The names, and when each was set."""
        return await self._store.saved(KIND, self._scope(repo)) if self._store else {}

    async def version(self, repo: RepoRef) -> str:
        """Changes whenever a variable does. It says nothing about the values."""
        saved = await self.saved(repo)
        return hashlib.sha256(repr(sorted(saved.items())).encode()).hexdigest() if saved else ""

    async def add(self, repo: RepoRef, text: str) -> None:
        if self._store:
            await self._store.save(KIND, self._scope(repo), parse_env(text))

    async def remove(self, repo: RepoRef, name: str) -> None:
        if self._store:
            await self._store.remove(KIND, self._scope(repo), name)
