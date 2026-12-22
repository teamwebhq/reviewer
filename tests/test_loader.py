from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from reviewbyrobot.domain import Resources
from reviewbyrobot.plugins import Forge, PluginError, SandboxProvider
from reviewbyrobot.plugins.loader import available, load, load_all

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


def test_an_external_plugin_does_not_get_our_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    from reviewbyrobot.plugins.external import _environment

    for name in (
        "ENCRYPTION_KEY",
        "SETUP_TOKEN",
        "PLUGIN_FORGE_PRIVATE_KEY",
        "PLUGIN_AGENT_API_KEY",
    ):
        monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("PLUGIN_SANDBOX_REGION", "somewhere")
    env = _environment()
    assert "secret" not in env.values()
    assert env["PLUGIN_SANDBOX_REGION"] == "somewhere" and "PATH" in env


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
async def test_railway_entry_point_describes_itself_and_needs_a_token() -> None:
    sandbox = await load("sandbox", "railway")
    try:
        assert sandbox.name == "railway"
        assert {c.value for c in sandbox.capabilities} == {
            "snapshot",
            "fork",
            "public_url",
            "docker",
        }
        assert [step.id for step in sandbox.setup_steps()] == ["railway-token"]
        with pytest.raises(PluginError, match="needs a project token"):
            await sandbox.create(labels={}, resources=Resources())
    finally:
        await sandbox.aclose()
