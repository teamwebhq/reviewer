from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from pr_reviewer.domain import Resources
from pr_reviewer.plugins import Forge, PluginError, SandboxProvider
from pr_reviewer.plugins.loader import available, load, load_all

RAILWAY_PLUGIN = Path(__file__).parents[1] / "plugins" / "sandbox-railway" / "dist" / "main.js"
needs_node = pytest.mark.skipif(
    shutil.which("node") is None or not RAILWAY_PLUGIN.is_file(),
    reason="node or the built sandbox-railway plugin is missing",
)


def test_entry_points_registered() -> None:
    assert "fake" in available("forge")
    assert {"fake", "railway"} <= set(available("sandbox"))
    assert "fake" in available("agent")
    assert "memory" in available("store")


async def test_load_by_name() -> None:
    forge = await load("forge", "fake")
    assert isinstance(forge, Forge)


async def test_unknown_plugin_lists_alternatives() -> None:
    with pytest.raises(PluginError, match="available: fake"):
        await load("forge", "gitlab")


async def test_unknown_kind() -> None:
    with pytest.raises(PluginError):
        await load("deployer", "fake")


async def test_load_all() -> None:
    plugins = await load_all(
        {"forge": "fake", "sandbox": "fake", "agent": "fake", "store": "memory"}, {}
    )
    try:
        assert plugins.sandbox.name == "fake"
    finally:
        await plugins.aclose()


@needs_node
async def test_exec_plugin(tmp_path: Path) -> None:
    sandbox = await load(
        "sandbox", f"exec:node {RAILWAY_PLUGIN} --backend=fake", {"root": str(tmp_path)}
    )
    try:
        assert isinstance(sandbox, SandboxProvider)
        assert sandbox.name == "railway-fake"
    finally:
        await sandbox.aclose()


@needs_node
async def test_railway_entry_point_describes_itself_and_refuses_until_implemented() -> None:
    sandbox = await load("sandbox", "railway", {"token": "x", "environment_id": "y"})
    try:
        assert sandbox.name == "railway"
        assert {c.value for c in sandbox.capabilities} == {
            "snapshot",
            "fork",
            "public_url",
            "docker",
        }
        assert [step.id for step in sandbox.setup_steps()] == ["railway-token"]
        with pytest.raises(PluginError, match="not implemented"):
            await sandbox.create(labels={}, resources=Resources())
    finally:
        await sandbox.aclose()
