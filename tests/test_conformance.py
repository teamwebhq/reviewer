"""Runs the conformance suites against the plugins that can run without credentials."""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from reviewbyrobot.domain import PullRequest, PullRequestRef, RepoRef
from reviewbyrobot.plugins.external import ExternalSandboxProvider
from reviewbyrobot.plugins.fakes import FakeForge, FakeSandboxProvider
from tests.conformance.forge import ForgeConformance
from tests.conformance.sandbox import RES, SandboxConformance, run

RAILWAY_PLUGIN = Path(__file__).parents[1] / "plugins" / "sandbox-railway" / "dist" / "main.js"


class TestFakeSandbox(SandboxConformance):
    @pytest.fixture
    async def provider(self, tmp_path: Path):
        provider = FakeSandboxProvider({"root": str(tmp_path)})
        yield provider
        await provider.aclose()


@pytest.mark.skipif(
    shutil.which("node") is None or not RAILWAY_PLUGIN.is_file(),
    reason="node or the built sandbox-railway plugin is missing (npm run build)",
)
class TestRailwayPluginOverJsonRpc(SandboxConformance):
    """The TypeScript plugin with its local backend: proves the JSON-RPC bridge and the
    plugin's protocol handling end to end."""

    @pytest.fixture
    async def provider(self, tmp_path: Path):
        provider = await ExternalSandboxProvider.start(
            ["node", str(RAILWAY_PLUGIN), "--backend=fake"], {"root": str(tmp_path)}
        )
        yield provider
        await provider.aclose()


@pytest.mark.skipif(
    "REVIEWBYROBOT_TEST_RAILWAY_TOKEN" not in os.environ,
    reason="set REVIEWBYROBOT_TEST_RAILWAY_TOKEN to a project token to run on real sandboxes",
)
class TestRailwaySandbox(SandboxConformance):
    """The same suite on real Railway sandboxes. It costs a little and takes minutes."""

    @staticmethod
    async def start() -> ExternalSandboxProvider:
        return await ExternalSandboxProvider.start(
            ["node", str(RAILWAY_PLUGIN)],
            {"token": os.environ["REVIEWBYROBOT_TEST_RAILWAY_TOKEN"], "idle_minutes": "10"},
        )

    @pytest.fixture
    async def provider(self):
        provider = await self.start()
        yield provider
        await provider.aclose()

    async def test_labels_survive_a_plugin_restart(self, provider: ExternalSandboxProvider) -> None:
        labels = {"suite": "restart", "run": uuid4().hex}
        sb = await provider.create(labels=labels, resources=RES)
        copy = None
        try:
            copy = await provider.fork(sb, labels={**labels, "copy": "yes"}, resources=RES)
            size = await run(provider, copy, "nproc; free -m | awk '/Mem:/ {print $2}'")
            cpus, memory_mb = map(int, size.stdout.split())
            assert cpus == RES.cpu
            # Railway gives a bit more than asked (1235 MB for 1 GB); its default is ~7 GB.
            assert memory_mb < RES.memory_gb * 2000
            restarted = await self.start()
            try:
                found = await restarted.list(labels=labels)
                assert {s.id: s.labels for s in found} == {sb.id: sb.labels, copy.id: copy.labels}
                await restarted.destroy(sb)
                await restarted.destroy(sb)  # already gone: not an error
            finally:
                await restarted.aclose()
        finally:
            await provider.destroy(sb)  # destroyed behind this process's back
            if copy:
                await provider.destroy(copy)
        assert await provider.list(labels=labels) == []

    async def test_public_url_reaches_the_exposed_port(
        self, provider: ExternalSandboxProvider
    ) -> None:
        sb = await provider.create(labels={"test": "url"}, resources=RES, expose_port=3000)
        try:
            assert sb.public_url and sb.public_url.startswith("https://")
            await provider.write_file(sb, "site/index.html", b"hello from the sandbox")
            started = await run(
                provider,
                sb,
                "nohup python3 -m http.server 3000 >/dev/null 2>&1 </dev/null &",
                cwd="site",
            )
            assert started.exit_code == 0
            async with httpx.AsyncClient() as client:
                for _ in range(20):
                    response = await client.get(sb.public_url)
                    if response.status_code == 200:
                        break
                    await asyncio.sleep(1)
            assert response.text == "hello from the sandbox"
        finally:
            await provider.destroy(sb)


class TestFakeForge(ForgeConformance):
    @pytest.fixture
    def forge(self) -> FakeForge:
        return FakeForge()

    @pytest.fixture
    def pull_request(self, forge: FakeForge) -> PullRequest:
        ref = PullRequestRef(repo=RepoRef(forge="fake", owner="acme", name="app"), number=1)
        pr = PullRequest(
            ref=ref,
            title="Add thing",
            author="alice",
            head_sha="abc",
            head_branch="feature",
            base_sha="def",
            base_branch="main",
        )
        forge.pull_requests[ref] = pr
        return pr
