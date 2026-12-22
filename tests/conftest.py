"""Fixtures for tests that review a real git repository, with everything else faked."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from reviewbyrobot.commands import Commands
from reviewbyrobot.db import make_engine, make_sessionmaker, run_migrations
from reviewbyrobot.domain import (
    AgentResult,
    AgentTask,
    AgentUsage,
    BranchTip,
    CloneCredentials,
    PullRequest,
    PullRequestRef,
    RepoRef,
)
from reviewbyrobot.explain import Explainer
from reviewbyrobot.jobs import JobQueue
from reviewbyrobot.onboarding import Onboarding
from reviewbyrobot.plugins.fakes import (
    FakeAgent,
    FakeForge,
    FakeSandboxProvider,
    MemoryArtifactStore,
)
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.review import Reviewer
from reviewbyrobot.review_settings import ReviewSettingsStore
from reviewbyrobot.web.report import ReportPage
from reviewbyrobot.workspace import execute

REPO = RepoRef(forge="fake", owner="acme", name="app")
REF = PullRequestRef(repo=REPO, number=1)
FINDING = {
    "file": "./app.py",
    "line": 2,
    "severity": 80,
    "confidence": 90,
    "category": "bug",
    "title": "Subtracts",
    "body": "add() subtracts.",
}


def git(cwd: Path, *args: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull}
    done = subprocess.run(
        ["git", *identity, *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


class LocalForge(FakeForge):
    """Fakes everything but the repository, which is a real one on disk."""

    path: Path

    async def clone_credentials(self, repo: RepoRef, *, write: bool = False) -> CloneCredentials:
        assert not write
        return CloneCredentials(url=f"file://{self.path}")

    async def default_branch(self, repo: RepoRef) -> BranchTip:
        return BranchTip(repo=repo, name="main", sha=git(self.path, "rev-parse", "main"))


USAGE = AgentUsage(input_tokens=10, output_tokens=1, cost_usd=0.5, model="fake-1")


def is_later_look(task: AgentTask) -> bool:
    return "Another reviewer" in task.prompt


class WatchingAgent(FakeAgent):
    """Records what the checkout looks like when the agent starts."""

    diff = ""

    def __init__(self) -> None:
        super().__init__()
        self.looks: list[str] = []  # the prompts of the later looks at the same commit
        self.more: list[Any] = []  # what those find

    async def run(self, sandboxes, sandbox, task: AgentTask) -> AgentResult:
        if is_later_look(task):
            self.looks.append(task.prompt)
            output = self.more.pop(0) if self.more else {"summary": "Changes add.", "findings": []}
            return AgentResult(ok=output is not None, output=output, usage=USAGE)
        base = task.prompt.split("git diff ")[1].split(" ")[0]
        seen = await execute(sandboxes, sandbox, f"cd {task.workdir} && git diff {base} HEAD")
        self.diff = seen.stdout
        return await super().run(sandboxes, sandbox, task)


@pytest.fixture
def forge(tmp_path: Path) -> LocalForge:
    path = tmp_path / "origin"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    (path / "app.py").write_text("def add(a, b):\n    return a + b\n")
    git(path, "add", ".")
    git(path, "commit", "-qm", "first")
    git(path, "checkout", "-qb", "feature")
    (path / "app.py").write_text("def add(a, b):\n    return a - b\n")
    git(path, "commit", "-qam", "break it")
    head = git(path, "rev-parse", "HEAD")
    git(path, "checkout", "-q", "main")
    (path / "other.py").write_text("later = True\n")  # main has moved on since
    git(path, "add", ".")
    git(path, "commit", "-qm", "second")

    forge = LocalForge()
    forge.path = path
    forge.pull_requests[REF] = PullRequest(
        ref=REF,
        title="Change add",
        author="alice",
        head_sha=head,
        head_branch="feature",
        base_sha=git(path, "rev-parse", "HEAD"),
        base_branch="main",
    )
    return forge


@pytest.fixture
def agent() -> WatchingAgent:
    agent = WatchingAgent()
    agent.responses["review"] = {"summary": "Changes add.", "findings": [FINDING]}
    return agent


@pytest.fixture
def plugins(tmp_path: Path, forge: LocalForge, agent: WatchingAgent) -> Plugins:
    return Plugins(
        forge=forge,
        sandbox=FakeSandboxProvider({"root": str(tmp_path / "sandboxes")}),
        agent=agent,
        store=MemoryArtifactStore(),
    )


@pytest.fixture
async def sessions(tmp_path: Path):
    run_migrations(tmp_path / "test.db")
    engine = make_engine(tmp_path / "test.db")
    yield make_sessionmaker(engine)
    await engine.dispose()


@pytest.fixture
def reviewer(sessions, plugins: Plugins) -> Reviewer:
    return Reviewer(sessions, plugins)


def report_page(sessions, plugins: Plugins) -> ReportPage:
    explainer, onboarding = Explainer(sessions, plugins), Onboarding(sessions, plugins)
    commands = Commands(sessions, plugins, JobQueue(sessions), explainer, onboarding)
    return ReportPage(sessions, None, commands, ReviewSettingsStore(sessions))  # type: ignore[arg-type]
