from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from pr_reviewer.app import register_handlers
from pr_reviewer.db import make_engine, make_sessionmaker, run_migrations
from pr_reviewer.domain import (
    AgentResult,
    AgentTask,
    CheckState,
    CloneCredentials,
    Permission,
    PullRequest,
    PullRequestRef,
    RepoRef,
    Skill,
)
from pr_reviewer.events import CommandIssued, PullRequestChanged
from pr_reviewer.jobs import JobQueue
from pr_reviewer.plugins.fakes import FakeAgent, FakeForge, FakeSandboxProvider, MemoryArtifactStore
from pr_reviewer.plugins.loader import Plugins
from pr_reviewer.review import Reviewer, ReviewFailed, execute
from pr_reviewer.review_settings import (
    DEFAULTS,
    Kind,
    Pickiness,
    ReviewSettings,
    ReviewSettingsStore,
)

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


class WatchingAgent(FakeAgent):
    """Records what the checkout looks like when the agent starts."""

    diff = ""

    async def run(self, sandboxes, sandbox, task: AgentTask) -> AgentResult:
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


async def test_review(
    reviewer: Reviewer, plugins: Plugins, forge: LocalForge, agent: WatchingAgent
) -> None:
    review = await reviewer.review(REF)
    assert review
    # Only what the PR changed, although main has moved on.
    assert "+    return a - b" in agent.diff and "other.py" not in agent.diff
    [(_, summary, [finding])] = forge.reviews
    assert summary == "Changes add."
    assert finding.file == "app.py"
    assert review.findings[0].thread_id == forge.comments[0][0].thread.id  # type: ignore[union-attr]
    assert [s.state for _, s in forge.statuses] == [CheckState.RUNNING, CheckState.NEUTRAL]
    assert forge.statuses[-1][1].title == "1 finding"
    assert await plugins.sandbox.list(labels={}) == []


async def test_a_commit_is_reviewed_once_unless_forced(
    reviewer: Reviewer, forge: LocalForge, agent: WatchingAgent
) -> None:
    assert await reviewer.review(REF)
    assert await reviewer.review(REF) is None
    assert len(forge.reviews) == 1
    assert "earlier versions" not in agent.tasks[0].prompt
    assert await reviewer.review(REF, force=True)
    assert "- app.py:2 Subtracts" in agent.tasks[1].prompt

    agent.responses["review"] = {"summary": "Nothing new.", "findings": []}
    assert await reviewer.review(REF, force=True)
    status = forge.statuses[-1][1]
    assert (status.state, status.title) == (CheckState.NEUTRAL, "No new problems")


async def test_settings_shape_the_review(
    sessions, reviewer: Reviewer, forge: LocalForge, agent: WatchingAgent
) -> None:
    store = ReviewSettingsStore(sessions)
    skill = Skill(name="views", description="Use for views", content="Check permissions.")
    await store.save_skill(skill, on_by_default=True, new=True)
    await store.save(DEFAULTS, ReviewSettings(kinds=[Kind.BUG], instructions="Be brief."))
    own = ReviewSettings(pickiness=Pickiness.SERIOUS, instructions="Prices are in cents.")
    await store.save(store.scope(REPO), own)
    small = {"severity": 10, "confidence": 90}
    agent.responses["review"]["findings"] = [
        FINDING,
        {**FINDING, "title": "Unsure", "confidence": 60},
        {**FINDING, "title": "Small", **small},
        {**FINDING, "title": "Small, but asked for", "category": "custom", **small},
        {**FINDING, "title": "Off topic", "category": "style"},
    ]
    assert await reviewer.review(REF)
    [(_, _, findings)] = forge.reviews
    assert [f.title for f in findings] == ["Subtracts", "Small, but asked for"]
    [task] = agent.tasks
    assert "Be brief.\n\nPrices are in cents." in task.prompt
    assert "- views: Use for views" in task.prompt
    assert task.skills == [skill]
    category = task.output_schema["$defs"]["ReportedFinding"]["properties"]["category"]
    assert category["enum"] == ["bug", "custom"]


async def test_drafts_wait(reviewer: Reviewer, forge: LocalForge) -> None:
    forge.pull_requests[REF] = forge.pull_requests[REF].model_copy(update={"is_draft": True})
    assert await reviewer.review(REF) is None
    assert forge.statuses == []


async def test_clean_pull_request(
    reviewer: Reviewer, forge: LocalForge, agent: WatchingAgent
) -> None:
    agent.responses["review"] = {"summary": "Fine.", "findings": []}
    assert await reviewer.review(REF)
    assert forge.statuses[-1][1].state is CheckState.SUCCESS


@pytest.mark.parametrize("answer", [None, {"summary": "x"}])
async def test_failure_is_visible_cleans_up_and_can_be_retried(
    reviewer: Reviewer, plugins: Plugins, forge: LocalForge, agent: WatchingAgent, answer
) -> None:
    good = agent.responses.pop("review")
    if answer:
        agent.responses["review"] = answer
    with pytest.raises(ReviewFailed):
        await reviewer.review(REF)
    assert forge.reviews == []
    assert forge.statuses[-1][1].title == "The review failed"
    assert await plugins.sandbox.list(labels={}) == []
    agent.responses["review"] = good
    assert await reviewer.review(REF)


async def test_events_lead_to_reviews(
    sessions, plugins: Plugins, reviewer: Reviewer, forge: LocalForge
) -> None:
    queue = JobQueue(sessions)
    settings = ReviewSettingsStore(sessions)
    register_handlers(queue, plugins, reviewer, settings)

    async def deliver(event) -> int:
        before = len(forge.reviews)
        await queue.enqueue("forge_event", {"event": event.model_dump(mode="json")})
        while await queue.run_one():
            pass
        return len(forge.reviews) - before

    def changed(action: str, **extra) -> PullRequestChanged:
        return PullRequestChanged(
            delivery_id="d", pr=REF, action=action, actor="a", head_sha="x", **extra
        )

    def command(name: str) -> CommandIssued:
        return CommandIssued(delivery_id="d", pr=REF, author="alice", command=name)

    assert await deliver(changed("opened")) == 0  # nobody switched the repository on
    await settings.set_enabled(REPO, True)
    assert await deliver(changed("closed")) == 0
    assert await deliver(changed("updated", by_self=True)) == 0
    assert await deliver(changed("opened")) == 1
    assert await deliver(changed("updated")) == 0  # the same commit
    assert await deliver(command("review")) == 0  # alice can only read
    forge.permissions[(REPO, "alice")] = Permission.WRITE
    assert await deliver(command("review")) == 1
    assert await deliver(command("dance")) == 0
    await settings.set_enabled(REPO, False)
    assert await deliver(command("review")) == 0
