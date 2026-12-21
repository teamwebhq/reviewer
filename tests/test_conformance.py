"""Runs the conformance suites against the plugins that can run without credentials."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from pr_reviewer.domain import PullRequest, PullRequestRef, RepoRef
from pr_reviewer.plugins.external import ExternalSandboxProvider
from pr_reviewer.plugins.fakes import FakeForge, FakeSandboxProvider
from tests.conformance.forge import ForgeConformance
from tests.conformance.sandbox import SandboxConformance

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
    "PR_REVIEWER_TEST_RAILWAY_TOKEN" not in os.environ,
    reason="set PR_REVIEWER_TEST_RAILWAY_TOKEN to a project token to run on real sandboxes",
)
class TestRailwaySandbox(SandboxConformance):
    """The same suite on real Railway sandboxes. It costs a little and takes minutes."""

    @pytest.fixture
    async def provider(self):
        provider = await ExternalSandboxProvider.start(
            ["node", str(RAILWAY_PLUGIN)],
            {"token": os.environ["PR_REVIEWER_TEST_RAILWAY_TOKEN"], "idle_minutes": "10"},
        )
        yield provider
        await provider.aclose()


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
