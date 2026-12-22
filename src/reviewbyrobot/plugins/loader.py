"""Discovers and instantiates plugins.

A plugin is selected per kind by name. The name is either a registered entry point in the
`reviewbyrobot.<kind>s` group, or `exec:<command line>` for an out-of-process plugin.
Entry points may be classes or (async) factories taking an options mapping.
"""

from __future__ import annotations

import inspect
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import Any

from reviewbyrobot.plugins.external import ExternalSandboxProvider
from reviewbyrobot.plugins.interfaces import (
    Agent,
    ArtifactStore,
    Forge,
    PluginError,
    SandboxProvider,
)

KINDS: dict[str, type] = {
    "forge": Forge,
    "sandbox": SandboxProvider,
    "agent": Agent,
    "store": ArtifactStore,
}

_GROUPS = {
    "forge": "reviewbyrobot.forges",
    "sandbox": "reviewbyrobot.sandboxes",
    "agent": "reviewbyrobot.agents",
    "store": "reviewbyrobot.stores",
}

_EXTERNAL = {"sandbox": ExternalSandboxProvider}


def available(kind: str) -> list[str]:
    return sorted(ep.name for ep in entry_points(group=_GROUPS[kind]))


async def load(kind: str, name: str, options: Mapping[str, str] | None = None) -> Any:
    if kind not in KINDS:
        raise PluginError(f"unknown plugin kind {kind!r}")
    options = options or {}

    if name.startswith("exec:"):
        proxy = _EXTERNAL.get(kind)
        if proxy is None:
            raise PluginError(f"out-of-process {kind} plugins are not supported yet")
        plugin = await proxy.start(shlex.split(name.removeprefix("exec:")), options)
    else:
        matches = [ep for ep in entry_points(group=_GROUPS[kind]) if ep.name == name]
        if not matches:
            raise PluginError(
                f"no {kind} plugin named {name!r}; available: {', '.join(available(kind))}"
            )
        factory = matches[0].load()
        plugin = factory(options)
        if inspect.isawaitable(plugin):
            plugin = await plugin

    if not isinstance(plugin, KINDS[kind]):
        raise PluginError(f"{kind} plugin {name!r} does not implement the {kind} interface")
    return plugin


@dataclass
class Plugins:
    forge: Forge
    sandbox: SandboxProvider
    agent: Agent
    store: ArtifactStore

    async def aclose(self) -> None:
        for plugin in (self.forge, self.sandbox, self.agent, self.store):
            await plugin.aclose()


async def load_all(
    selection: Mapping[str, str], options: Mapping[str, Mapping[str, str]]
) -> Plugins:
    loaded: dict[str, Any] = {}
    try:
        for kind in KINDS:
            loaded[kind] = await load(kind, selection[kind], options.get(kind))
    except BaseException:
        for plugin in loaded.values():
            await plugin.aclose()
        raise
    return Plugins(**loaded)
