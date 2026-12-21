"""The artifact store that needs nothing but a disk."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path

from pr_reviewer.domain import SetupStep
from pr_reviewer.plugins.capabilities import Capability
from pr_reviewer.plugins.interfaces import PluginError


class DiskArtifactStore:
    name = "disk"
    capabilities: frozenset[Capability] = frozenset()

    def __init__(self, options: Mapping[str, str] | None = None) -> None:
        self._root = Path((options or {}).get("root") or "data/artifacts").resolve()

    def setup_steps(self) -> list[SetupStep]:
        return []

    async def aclose(self) -> None:
        return None

    def _path(self, key: str) -> Path:
        path = (self._root / key).resolve()
        if not path.is_relative_to(self._root) or path == self._root:
            raise PluginError(f"invalid artifact key: {key}")
        return path

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        def write(path: Path) -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        await asyncio.to_thread(write, self._path(key))

    async def get(self, key: str) -> bytes:
        try:
            return await asyncio.to_thread(self._path(key).read_bytes)
        except OSError:
            raise PluginError(f"no such artifact: {key}") from None

    async def url(self, key: str, ttl_s: int = 3600) -> str:
        return self._path(key).as_uri()
