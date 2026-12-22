from __future__ import annotations

from typing import Any

import pytest

from reviewbyrobot.db.models import FindingRow
from reviewbyrobot.domain import (
    AgentResult,
    AgentTask,
    CheckState,
    CommentRef,
    CommitRef,
    Patch,
    Permission,
    PullRequest,
    ThreadComment,
    ThreadRef,
)
from reviewbyrobot.events import CommentReplied
from reviewbyrobot.findings import Findings
from reviewbyrobot.plugins.interfaces import HeadMoved, PluginError, UnsupportedOperation
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.replies import Replier
from reviewbyrobot.review import Reviewer
from reviewbyrobot.workspace import execute
from tests.conftest import REF, REPO, LocalForge, WatchingAgent, git


class FixingAgent(WatchingAgent):
    """For a fix, runs a shell command in the checkout."""

    command = "sed -i.bak 's/a - b/a + b/' app.py && rm app.py.bak && touch new.py"
    prompts: list[str]

    async def run(self, sandboxes, sandbox, task: AgentTask) -> AgentResult:
        if task.allow_edits:
            await execute(sandboxes, sandbox, f"cd {task.workdir} && {self.command}")
        return await super().run(sandboxes, sandbox, task)

    async def complete(self, prompt: str, output_schema: dict[str, Any]) -> dict[str, Any]:
        self.prompts = [*getattr(self, "prompts", []), prompt]
        return await super().complete(prompt, output_schema)


@pytest.fixture
def agent() -> FixingAgent:
    finding = {
        "file": "app.py",
        "line": 2,
        "severity": 80,
        "confidence": 90,
        "category": "bug",
        "title": "Subtracts",
        "body": "add() subtracts.",
    }
    agent = FixingAgent()
    agent.responses |= {
        "review": {"summary": "Changes add.", "findings": [finding]},
        "answer": {"answer": "Because of the minus."},
        "fix": {"fixed": True, "commit_message": "Add, don't subtract", "explanation": "Plus now."},
    }
    return agent


@pytest.fixture
async def finding(reviewer: Reviewer, forge: LocalForge) -> FindingRow:
    forge.permissions[(REPO, "alice")] = Permission.WRITE
    review = await reviewer.review(REF)
    assert review
    return review.findings[0]


class Conversation:
    def __init__(
        self, sessions, plugins: Plugins, forge: LocalForge, agent: FixingAgent, finding: FindingRow
    ) -> None:
        self.replier = Replier(sessions, plugins)
        self.findings = Findings(sessions)
        self.forge, self.agent, self.id = forge, agent, finding.id
        self.thread = ThreadRef(pr=REF, id=finding.thread_id or "")

    async def say(self, body: str, intent: str, *, author: str = "alice", reason: str = "") -> str:
        """Reply in the thread. Returns what the reviewer says back, if anything."""
        self.agent.responses["complete"] = {"intent": intent, "reason": reason}
        self.forge.replies.append((self.thread, ThreadComment(author=author, body=body)))
        before = len(self.forge.comments)
        comment = CommentRef(pr=REF, id="99", thread=self.thread)
        event = CommentReplied(
            delivery_id="d", comment=comment, in_reply_to=comment, author=author, body=body
        )
        await self.replier.acknowledge(event)
        await self.replier.handle(event)
        said = self.forge.comments[before:]
        assert all(ref.thread == self.thread for ref, _ in said) and len(said) <= 1
        return said[0][1] if said else ""

    async def status(self) -> str:
        [finding] = await self.findings.of(REF)
        return finding.status


@pytest.fixture
def talk(sessions, plugins, forge, agent, finding) -> Conversation:
    return Conversation(sessions, plugins, forge, agent, finding)


async def test_dismiss(talk: Conversation, forge: LocalForge) -> None:
    said = await talk.say("That's on purpose", "dismiss", reason="add is meant to subtract")
    assert said.startswith("Dismissed.") and "meant to subtract" in said
    assert await talk.status() == "dismissed"
    assert forge.resolved == {talk.thread}
    assert forge.statuses[-1][1].state is CheckState.SUCCESS
    assert [c.id for c in forge.acknowledged] == ["99"]
    assert "alice: That's on purpose" in talk.agent.prompts[0]


async def test_question(talk: Conversation, forge: LocalForge, plugins: Plugins) -> None:
    assert await talk.say("Why?", "question") == "Because of the minus."
    assert await talk.status() == "open"
    task = talk.agent.tasks[-1]
    assert not task.allow_edits and "Why?" in task.prompt and "add() subtracts." in task.prompt
    assert await plugins.sandbox.list(labels={}) == []


async def test_thanks_gets_no_answer(talk: Conversation) -> None:
    assert await talk.say("Thanks", "none") == ""


async def test_fix_is_one_commit(
    talk: Conversation, forge: LocalForge, reviewer: Reviewer, tmp_path
) -> None:
    head = forge.pull_requests[REF].head_sha
    talk.agent.command += " && git add new.py && git -c user.name=x -c user.email=x commit -qm own"
    said = await talk.say("Yes please", "fix")
    [(_, [patch])] = forge.pushes
    assert patch.message == "Add, don't subtract" and patch.finding_id == talk.id
    git(forge.path, "checkout", "-q", head)
    (tmp_path / "fix.patch").write_text(patch.mbox)
    git(forge.path, "apply", str(tmp_path / "fix.patch"))
    assert "a + b" in (forge.path / "app.py").read_text()
    assert (forge.path / "new.py").exists()

    ref, status = forge.statuses[-1]
    assert status.state is CheckState.PENDING
    [row] = await talk.findings.of(REF)
    assert row.status == "fixed" and said == f"Fixed in {row.fixed_in}. Plus now."
    assert forge.resolved == {talk.thread}
    # Its review only has to look at what came after the reviewed commit.
    fixed = forge.pull_requests[REF].model_copy(update={"head_sha": row.fixed_in})
    assert await talk.findings.last_reviewed(fixed) == head


async def test_agent_may_decline_to_fix(talk: Conversation, forge: LocalForge) -> None:
    talk.agent.responses["fix"] = {"fixed": False, "explanation": "It is fine already."}
    assert await talk.say("Fix it", "fix") == "It is fine already."
    assert forge.pushes == [] and await talk.status() == "open"


async def test_only_writers_get_fixes_and_dismissals(talk: Conversation, forge: LocalForge) -> None:
    assert "Only people who can push" in await talk.say("Fix it", "fix", author="bob")
    assert await talk.say("Nonsense", "dismiss", author="bob") == "Because of the minus."
    assert forge.pushes == [] and await talk.status() == "open"


@pytest.mark.parametrize(
    ("change", "says"), [({"is_fork": True}, "a fork"), ({"is_open": False}, "closed")]
)
async def test_fix_needs_an_open_branch(
    talk: Conversation, forge: LocalForge, change: dict, says: str
) -> None:
    forge.pull_requests[REF] = forge.pull_requests[REF].model_copy(update=change)
    assert says in await talk.say("Fix it", "fix")
    assert forge.pushes == []


@pytest.mark.parametrize(
    ("errors", "says", "status"),
    [
        ([HeadMoved("x")], "Fixed in", "fixed"),
        ([HeadMoved("x"), HeadMoved("x")], "keeps moving", "open"),
        ([UnsupportedOperation("it is protected")], "it is protected", "open"),
        ([PluginError("token abc")], "Something went wrong", "open"),
    ],
)
async def test_push_problems(
    talk: Conversation,
    forge: LocalForge,
    monkeypatch: pytest.MonkeyPatch,
    errors: list[Exception],
    says: str,
    status: str,
) -> None:
    push = forge.push

    async def flaky(pr: PullRequest, patches: list[Patch]) -> list[CommitRef]:
        if errors:
            raise errors.pop(0)
        return await push(pr, patches)

    monkeypatch.setattr(forge, "push", flaky)
    said = await talk.say("Fix it", "fix")
    assert says in said and "abc" not in said
    assert await talk.status() == status


async def test_other_threads_are_left_alone(talk: Conversation, forge: LocalForge) -> None:
    talk.thread = ThreadRef(pr=REF, id="someone-elses")
    assert await talk.say("Fix it", "fix") == ""
    assert forge.acknowledged == []
