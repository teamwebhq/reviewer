"""Proxies that make an out-of-process plugin look like an in-process one.

Protocol (version 1), JSON-RPC methods the plugin must implement:

- `describe` -> {"protocol": 1, "kind": "sandbox", "name": str, "capabilities": [str],
  "setup_steps": [SetupStep]}
- `configure` {"options": {str: str}} -> {}
- `sandbox.create` {"labels", "resources", "from_snapshot", "expose_port"} -> Sandbox
- `sandbox.exec` {"sandbox", "command", "env", "cwd", "timeout_s"} -> {"exit_code"},
  streaming `sandbox.exec.output` notifications {"request_id", "kind", "data"} first
- `sandbox.read_file` {"sandbox", "path"} -> {"data_b64"}
- `sandbox.write_file` {"sandbox", "path", "data_b64"} -> {}
- `sandbox.snapshot` {"sandbox", "name"} -> SnapshotRef
- `sandbox.delete_snapshot` {"snapshot"} -> {}
- `sandbox.fork` {"sandbox", "labels", "resources"} -> Sandbox
- `sandbox.destroy` {"sandbox"} -> {}
- `sandbox.list` {"labels"} -> [Sandbox]
"""

from __future__ import annotations

import base64
import os
import shlex
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

from reviewbyrobot.domain import ExecEvent, Resources, Sandbox, SetupStep, SnapshotRef
from reviewbyrobot.plugins.capabilities import Capability
from reviewbyrobot.plugins.interfaces import PluginError
from reviewbyrobot.plugins.jsonrpc import StdioJsonRpcClient

PROTOCOL_VERSION = 1


class ExternalSandboxProvider:
    def __init__(self, client: StdioJsonRpcClient) -> None:
        self._rpc = client
        self.name = "external"
        self.capabilities: frozenset[Capability] = frozenset()
        self._setup_steps: list[SetupStep] = []

    @classmethod
    async def start(
        cls, argv: list[str], options: Mapping[str, str] | None = None
    ) -> ExternalSandboxProvider:
        provider = cls(StdioJsonRpcClient(argv, env=_environment()))
        info = await provider._rpc.request("describe")
        if info.get("protocol") != PROTOCOL_VERSION:
            raise PluginError(f"unsupported plugin protocol {info.get('protocol')!r}")
        if info.get("kind") != "sandbox":
            raise PluginError(f"plugin is a {info.get('kind')!r}, not a sandbox")
        provider.name = info["name"]
        known = {c.value for c in Capability}
        provider.capabilities = frozenset(
            Capability(c) for c in info.get("capabilities", []) if c in known
        )
        provider._setup_steps = [SetupStep.model_validate(s) for s in info.get("setup_steps", [])]
        await provider._rpc.request("configure", {"options": dict(options or {})})
        return provider

    def setup_steps(self) -> list[SetupStep]:
        return list(self._setup_steps)

    async def aclose(self) -> None:
        await self._rpc.aclose()

    @staticmethod
    def _dump(model: Any) -> Any:
        return None if model is None else model.model_dump(mode="json")

    async def create(
        self,
        *,
        labels: Mapping[str, str],
        resources: Resources,
        from_snapshot: SnapshotRef | None = None,
        expose_port: int | None = None,
    ) -> Sandbox:
        result = await self._rpc.request(
            "sandbox.create",
            {
                "labels": dict(labels),
                "resources": self._dump(resources),
                "from_snapshot": self._dump(from_snapshot),
                "expose_port": expose_port,
            },
        )
        return Sandbox.model_validate(result)

    async def exec(
        self,
        sandbox: Sandbox,
        command: str,
        *,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
        timeout_s: int = 600,
    ) -> AsyncIterator[ExecEvent]:
        params = {
            "sandbox": self._dump(sandbox),
            "command": command,
            "env": dict(env or {}),
            "cwd": cwd,
            "timeout_s": timeout_s,
        }
        async for item in self._rpc.stream("sandbox.exec", params):
            if "result" in item:
                yield ExecEvent(kind="exit", exit_code=int(item["result"]["exit_code"]))
            elif item["method"] == "sandbox.exec.output":
                p = item["params"]
                yield ExecEvent(kind=p["kind"], data=p.get("data", ""))

    async def read_file(self, sandbox: Sandbox, path: str) -> bytes:
        result = await self._rpc.request(
            "sandbox.read_file", {"sandbox": self._dump(sandbox), "path": path}
        )
        return base64.b64decode(result["data_b64"])

    async def write_file(self, sandbox: Sandbox, path: str, data: bytes) -> None:
        await self._rpc.request(
            "sandbox.write_file",
            {
                "sandbox": self._dump(sandbox),
                "path": path,
                "data_b64": base64.b64encode(data).decode(),
            },
        )

    async def snapshot(self, sandbox: Sandbox, name: str) -> SnapshotRef:
        result = await self._rpc.request(
            "sandbox.snapshot", {"sandbox": self._dump(sandbox), "name": name}
        )
        return SnapshotRef.model_validate(result)

    async def delete_snapshot(self, snapshot: SnapshotRef) -> None:
        await self._rpc.request("sandbox.delete_snapshot", {"snapshot": self._dump(snapshot)})

    async def fork(
        self, sandbox: Sandbox, *, labels: Mapping[str, str], resources: Resources
    ) -> Sandbox:
        result = await self._rpc.request(
            "sandbox.fork",
            {
                "sandbox": self._dump(sandbox),
                "labels": dict(labels),
                "resources": self._dump(resources),
            },
        )
        return Sandbox.model_validate(result)

    async def destroy(self, sandbox: Sandbox) -> None:
        await self._rpc.request("sandbox.destroy", {"sandbox": self._dump(sandbox)})

    async def list(self, *, labels: Mapping[str, str]) -> list[Sandbox]:
        result = await self._rpc.request("sandbox.list", {"labels": dict(labels)})
        return [Sandbox.model_validate(s) for s in result]


def _environment() -> dict[str, str]:
    """This process's environment without our own secrets, and without the options of other
    plugins. A plugin gets its options through `configure`."""
    ours = ("ENCRYPTION_KEY", "SETUP_TOKEN")
    return {
        name: value
        for name, value in os.environ.items()
        if name not in ours
        and (not name.startswith("PLUGIN_") or name.startswith("PLUGIN_SANDBOX_"))
    }


def _railway_plugin_argv() -> list[str]:
    explicit = os.environ.get("REVIEWBYROBOT_RAILWAY_PLUGIN")
    if explicit:
        return shlex.split(explicit)
    # Source checkout / Docker image layout: <root>/plugins/sandbox-railway/dist/main.js
    root = Path(__file__).resolve().parents[3]
    main_js = root / "plugins" / "sandbox-railway" / "dist" / "main.js"
    if not main_js.is_file():
        raise PluginError(
            f"Railway sandbox plugin not built at {main_js}; run `npm run build` in "
            "plugins/sandbox-railway or set REVIEWBYROBOT_RAILWAY_PLUGIN"
        )
    return ["node", str(main_js)]


async def railway_sandbox(options: Mapping[str, str] | None = None) -> ExternalSandboxProvider:
    """Entry point for SANDBOX=railway: the TypeScript plugin, run out of process."""
    return await ExternalSandboxProvider.start(_railway_plugin_argv(), options)
