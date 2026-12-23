from __future__ import annotations

import pytest

from reviewbyrobot.app import register_handlers
from reviewbyrobot.cleanup import Cleanup
from reviewbyrobot.commands import Commands
from reviewbyrobot.conflicts import Resolver
from reviewbyrobot.domain import (
    AgentResult,
    AgentTask,
    AgentTaskKind,
    CheckState,
    CommitRef,
    Mergeability,
    Permission,
    ThreadComment,
    ThreadRef,
)
from reviewbyrobot.environment import Environments
from reviewbyrobot.events import BranchPushed, CommandIssued, PullRequestChanged
from reviewbyrobot.explain import Explainer
from reviewbyrobot.findings import Findings
from reviewbyrobot.fixes import MAX_AUTOMATIC_PER_PR, MAX_ROUNDS, NOT_FIXED, Fixer
from reviewbyrobot.jobs import JobQueue
from reviewbyrobot.onboarding import Onboarding
from reviewbyrobot.plugins.interfaces import HeadMoved, PluginError, UnsupportedOperation
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.replies import Replier
from reviewbyrobot.review import Reviewer
from reviewbyrobot.review_settings import Autofix, ReviewSettings, ReviewSettingsStore
from reviewbyrobot.workspace import execute
from tests.conftest import FINDING, REF, REPO, LocalForge, WatchingAgent, git, is_later_look


class WorkingAgent(WatchingAgent):
    """Runs a shell command per task that may edit, picked by a word in the prompt."""

    commands: dict[str, str]
    seen: list[str]

    async def run(self, sandboxes, sandbox, task: AgentTask) -> AgentResult:
        if not task.allow_edits:
            return await super().run(sandboxes, sandbox, task)
        self.tasks.append(task)
        about = task.prompt
        word = next((w for w in self.commands if w in about), None)
        if word is None:
            return AgentResult(ok=False, error="no idea")
        await execute(sandboxes, sandbox, f"cd {task.workdir} && {self.commands[word]}")
        output = self.responses.get(word) or self.responses[task.kind.value]
        return AgentResult(ok=True, output=output)


@pytest.fixture
def agent() -> WorkingAgent:
    agent = WorkingAgent()
    agent.commands = {
        "Subtracts": "sed -i.bak 's/a - b/a + b/' app.py && rm app.py.bak "
        "&& mkdir __pycache__ && touch __pycache__/app.pyc",
        "Undocumented": "echo '# adds' >> app.py",
        "Doubtful": "echo junk > junk.txt",
    }
    agent.responses = {
        "review": {
            "summary": "Three.",
            "findings": [
                {**FINDING, "title": "Undocumented", "severity": 40},
                {**FINDING, "title": "Subtracts"},
                {**FINDING, "title": "Doubtful", "severity": 70},
                {**FINDING, "title": "Unsure", "confidence": 60},
            ],
        },
        "fix": {"fixed": True, "commit_message": "Fix it", "explanation": "Done."},
        "Doubtful": {"fixed": False, "explanation": "Do you want A or B?"},
        "resolve_conflicts": {"resolved": True, "explanation": "Kept both."},
    }
    return agent


class App:
    """The job handlers, with a queue that runs until it is empty."""

    def __init__(self, sessions, plugins: Plugins, saved=None) -> None:
        self.sessions, self.plugins = sessions, plugins
        self.queue = JobQueue(sessions)
        self.settings = ReviewSettingsStore(sessions)
        self.findings = Findings(sessions)
        parts = [
            part(sessions, plugins, saved=saved) for part in (Reviewer, Replier, Fixer, Resolver)
        ]
        explainer = Explainer(sessions, plugins, saved)
        onboarding = Onboarding(sessions, plugins)
        self.commands = Commands(sessions, plugins, self.queue, explainer, onboarding)
        register_handlers(
            self.queue,
            plugins,
            *parts,
            self.settings,
            Environments(sessions, plugins, saved),
            explainer,
            Cleanup(sessions, plugins),
            onboarding,
            self.commands,
        )  # type: ignore[arg-type]

    async def configure(self, **settings) -> None:
        quiet = {"explain": False, "explore": False}  # unless a test is about these
        own = ReviewSettings(enabled=True, **{**quiet, **settings})
        await self.settings.save(self.settings.scope(REPO), own)

    async def deliver(self, event) -> None:
        await self.queue.enqueue("forge_event", {"event": event.model_dump(mode="json")})
        while await self.queue.run_one():
            pass

    async def opened(self) -> None:
        await self.deliver(
            PullRequestChanged(delivery_id="d", pr=REF, action="opened", actor="a", head_sha="x")
        )

    async def command(self, name: str, args: str = "") -> None:
        await self.deliver(
            CommandIssued(delivery_id="d", pr=REF, author="alice", command=name, args=args)
        )

    async def statuses(self) -> dict[str, str]:
        return {f.title: f.status for f in await self.findings.of(REF)}


@pytest.fixture
def app(sessions, plugins: Plugins, forge: LocalForge, monkeypatch: pytest.MonkeyPatch) -> App:
    monkeypatch.setattr("reviewbyrobot.app.CONFLICT_DELAY_S", 0)
    forge.permissions[(REPO, "alice")] = Permission.WRITE
    return App(sessions, plugins)


async def test_nothing_is_pushed_by_default(app: App, forge: LocalForge) -> None:
    await app.configure()
    forge.mergeable[REF] = Mergeability.CONFLICTING
    await app.opened()
    assert len(forge.reviews) == 1
    assert forge.pushes == [] and forge.merges == []


async def test_fixes_what_it_is_sure_about(app: App, forge: LocalForge, tmp_path) -> None:
    await app.configure(autofix=Autofix.ALL)
    await app.opened()
    [(_, patches)] = forge.pushes  # together, so that CI runs once
    assert len(patches) == 2
    git(forge.path, "checkout", "-q", "feature")
    for patch in patches:
        (tmp_path / "fix.patch").write_text(patch.mbox)
        git(forge.path, "am", "-q", str(tmp_path / "fix.patch"))
    assert (forge.path / "app.py").read_text().endswith("return a + b\n# adds\n")
    assert not (forge.path / "junk.txt").exists()
    assert not (forge.path / "__pycache__").exists()
    assert await app.statuses() == {
        "Subtracts": "fixed",
        "Undocumented": "fixed",
        "Doubtful": "open",
        "Unsure": "open",
    }
    said = [body for _, body in forge.comments]
    assert f"Do you want A or B?\n\n{NOT_FIXED}" in said
    assert len([s for s in said if s.startswith("Fixed in ")]) == 2
    assert len(forge.resolved) == 2
    assert forge.statuses[-1][1].state is CheckState.PENDING  # until that is reviewed
    assert (await app.findings.state(REF)).automatic_fixes == 3


async def test_only_serious_ones(app: App, forge: LocalForge) -> None:
    await app.configure(autofix=Autofix.SERIOUS)
    await app.opened()
    [(_, [patch])] = forge.pushes
    assert "return a + b" in patch.mbox


async def test_automatic_fixes_stop_at_some_point(app: App, forge: LocalForge) -> None:
    await app.configure(autofix=Autofix.ALL)
    await app.findings.update_state(REF, automatic_fixes=MAX_AUTOMATIC_PER_PR)
    await app.opened()
    assert forge.pushes == []


async def test_forks_get_no_automatic_fixes_and_no_noise(app: App, forge: LocalForge) -> None:
    await app.configure(autofix=Autofix.ALL)
    forge.pull_requests[REF] = forge.pull_requests[REF].model_copy(update={"is_fork": True})
    await app.opened()
    assert forge.pushes == [] and len(forge.comments) == 4  # the findings


def next_steps(forge: LocalForge) -> dict[str, str]:
    _, _, findings = forge.reviews[-1]
    return {f.title: f.next_step.split("**")[1] for f in findings}


async def test_says_what_happens_next(app: App, forge: LocalForge) -> None:
    await app.configure(autofix=Autofix.SERIOUS)
    await app.opened()
    fixing, waiting = "I'm fixing this now.", "Waiting for you."
    assert next_steps(forge) == {
        "Subtracts": fixing,
        "Doubtful": fixing,
        "Undocumented": waiting,
        "Unsure": waiting,
    }
    summary = forge.reviews[-1][1]
    assert "I'm fixing 2 of these now. The other 2 are waiting for you." in summary
    assert not any(f.promised for f in await app.findings.of(REF))


async def test_promises_only_what_it_may_do(app: App, forge: LocalForge) -> None:
    await app.configure(autofix=Autofix.ALL)
    await app.findings.update_state(REF, automatic_fixes=MAX_AUTOMATIC_PER_PR - 1)
    await app.opened()
    assert list(next_steps(forge).values()).count("I'm fixing this now.") == 1
    assert "I make at most 20 fixes without being asked" in forge.reviews[-1][1]


async def test_forks_are_told_why(app: App, forge: LocalForge) -> None:
    await app.configure(autofix=Autofix.ALL)
    forge.pull_requests[REF] = forge.pull_requests[REF].model_copy(update={"is_fork": True})
    await app.opened()
    assert set(next_steps(forge).values()) == {"Waiting for you."}
    assert "because it comes from a fork" in forge.reviews[-1][1]
    assert "fix it" not in "".join(f.next_step for f in forge.reviews[-1][2])


async def test_a_failed_agent_is_no_secret(app: App, forge: LocalForge, agent) -> None:
    del agent.commands["Undocumented"]
    await app.configure(autofix=Autofix.ALL)
    await app.opened()
    assert len(forge.pushes) == 1  # the other one worked out
    [told] = [body for _, body in forge.comments if body.startswith("I couldn't fix this")]
    assert told.endswith(NOT_FIXED)
    assert not any(f.promised for f in await app.findings.of(REF))


@pytest.mark.parametrize("error", [HeadMoved("x"), UnsupportedOperation("no"), RuntimeError("x")])
async def test_no_promise_is_left_open(app: App, forge, monkeypatch, error: Exception) -> None:
    async def push(*_args):
        raise error

    monkeypatch.setattr(forge, "push", push)
    await app.configure(autofix=Autofix.ALL)
    await app.opened()
    told = [body for _, body in forge.comments if body.endswith(NOT_FIXED)]
    assert len(told) == 3 and forge.pushes == []
    assert not any(f.promised for f in await app.findings.of(REF))


async def test_a_promise_survives_a_failure_after_posting(app: App, forge, monkeypatch) -> None:
    await app.configure(autofix=Autofix.ALL)
    set_status = forge.set_status

    async def once_broken(pr, status):
        if status.state is not CheckState.RUNNING and not forge.pushes and not broken:
            broken.append(status)
            raise PluginError("away")
        await set_status(pr, status)

    broken: list = []
    monkeypatch.setattr(forge, "set_status", once_broken)
    app.queue._backoff_base_s = 0
    await app.opened()  # its job fails after posting the review, before the fixes, and runs again
    assert broken and len(forge.reviews) == 1 and len(forge.pushes) == 1


async def test_fix_command_takes_all_open_findings(
    app: App, forge: LocalForge, agent: WorkingAgent
) -> None:
    await app.configure()
    await app.command("fix")
    assert "no open findings" in forge.comments[-1][1]
    await app.opened()
    [dismissed] = [f for f in await app.findings.of(REF) if f.title == "Undocumented"]
    await app.findings.dismiss(dismissed, "")
    [first] = [f for f in await app.findings.of(REF) if f.title == "Subtracts"]
    thread = ThreadRef(pr=REF, id=first.thread_id or "")
    forge.replies.append((thread, ThreadComment(author="bob", body="Use math.add")))
    await app.command("fix")
    # "Unsure" fails in this agent, which doesn't stop the others.
    [(_, [patch])] = forge.pushes
    assert "return a + b" in patch.mbox
    assert any("bob: Use math.add" in t.prompt for t in agent.tasks)


async def test_moving_branch(app: App, forge: LocalForge, monkeypatch: pytest.MonkeyPatch) -> None:
    async def moved(*_args):
        raise HeadMoved("x")

    monkeypatch.setattr(forge, "push", moved)
    await app.configure()
    await app.opened()
    await app.command("fix")
    assert "keeps moving" in forge.comments[-1][1]
    assert "fixed" not in (await app.statuses()).values()


# --- Reviews of our own commits ------------------------------------------------------------


@pytest.fixture
def landing(app: App, forge: LocalForge, tmp_path, monkeypatch: pytest.MonkeyPatch) -> App:
    """Pushes end up on the branch, and the forge tells us about them."""

    async def push(pr, patches):
        forge.pushes.append((pr.ref, patches))
        git(forge.path, "checkout", "-q", "feature")
        shas = []
        for patch in patches:
            (tmp_path / "landing.patch").write_text(patch.mbox)
            git(forge.path, "am", "-q", str(tmp_path / "landing.patch"))
            shas.append(git(forge.path, "rev-parse", "HEAD"))
        git(forge.path, "checkout", "-q", "main")
        update = {"head_sha": shas[-1]}
        forge.pull_requests[REF] = forge.pull_requests[REF].model_copy(update=update)
        event = PullRequestChanged(
            delivery_id="d", pr=REF, action="updated", actor="r", head_sha="x", by_self=True
        )
        await app.queue.enqueue("forge_event", {"event": event.model_dump(mode="json")})
        return [CommitRef(repo=REPO, sha=sha) for sha in shas]

    monkeypatch.setattr(forge, "push", push)
    return app


def reviewing(agent: WorkingAgent, *rounds: list[dict]) -> list[str]:
    """What each review finds, the last one from then on. Returns their prompts as they come."""
    prompts: list[str] = []
    run = agent.run

    async def scripted(sandboxes, sandbox, task: AgentTask) -> AgentResult:
        if task.kind is AgentTaskKind.REVIEW and not is_later_look(task):
            found = rounds[min(len(prompts), len(rounds) - 1)]
            agent.responses["review"] = {"summary": "Adds add().", "findings": found}
            prompts.append(task.prompt)
        return await run(sandboxes, sandbox, task)

    agent.run = scripted  # type: ignore[method-assign]
    return prompts


SUBTRACTS = {**FINDING, "title": "Subtracts"}
WORSE = {**FINDING, "title": "Undocumented", "severity": 40}


async def test_own_mistakes_are_found_and_repaired(landing: App, forge, agent) -> None:
    prompts = reviewing(agent, [SUBTRACTS], [WORSE], [])
    await landing.configure()  # no automatic fixes
    head = forge.pull_requests[REF].head_sha
    await landing.opened()
    assert forge.pushes == []
    await landing.command("fix")
    first = git(forge.path, "rev-parse", "feature~1")
    assert len(forge.pushes) == 2 and len(prompts) == 3
    assert "automated fixer" not in prompts[0]
    assert f"{head}..HEAD" in prompts[1] and "app.py:2 Subtracts" in prompts[1]
    assert f"{first}..HEAD" in prompts[2] and "Subtracts" not in prompts[2]
    assert await landing.statuses() == {"Subtracts": "fixed", "Undocumented": "fixed"}
    assert forge.statuses[-1][1].state is CheckState.SUCCESS
    assert len(forge.reviews) == 2  # nothing is said about the last one


async def test_repairs_of_repairs_stop(landing: App, forge, agent) -> None:
    agent.commands["Undocumented"] = "echo '# more' >> app.py"
    prompts = reviewing(agent, [SUBTRACTS], [WORSE])
    await landing.configure()
    await landing.opened()
    await landing.command("fix")
    assert len(forge.pushes) == 1 + MAX_ROUNDS and len(prompts) == 2 + MAX_ROUNDS
    assert forge.statuses[-1][1].title == "1 open finding"
    # A full review is about the author's work too, and that isn't ours to change unasked.
    await landing.command("review")
    assert len(forge.pushes) == 1 + MAX_ROUNDS
    assert "automated fixer" not in prompts[-1]


@pytest.mark.parametrize("real", [True, False])
async def test_doubts_about_own_work_are_sorted_out(landing: App, forge, agent, real: bool) -> None:
    reviewing(agent, [SUBTRACTS], [{**WORSE, "confidence": 55}], [])
    if not real:
        said = {"fixed": False, "not_a_problem": True, "explanation": "It is documented."}
        agent.responses["Undocumented"] = said
    await landing.configure()
    await landing.opened()
    await landing.command("fix")
    assert len(forge.pushes) == 1 + real
    assert (await landing.statuses())["Undocumented"] == ("fixed" if real else "dismissed")
    assert forge.statuses[-1][1].state is CheckState.SUCCESS
    assert len(forge.resolved) == 2
    assert await landing.findings.lessons(REPO) == []


async def test_the_authors_problems_are_not_closed_unasked(app: App, forge, agent) -> None:
    said = {"fixed": False, "not_a_problem": True, "explanation": "It is documented."}
    agent.responses["Undocumented"] = said
    await app.configure(autofix=Autofix.ALL)
    await app.opened()
    assert (await app.statuses())["Undocumented"] == "open"


# --- Conflicts ---------------------------------------------------------------------------


@pytest.fixture
def conflict(forge: LocalForge, agent: WorkingAgent) -> str:
    """main changes the line that the pull request changed. Returns main's new commit."""
    (forge.path / "app.py").write_text("def add(a, b):\n    return b + a\n")
    git(forge.path, "commit", "-qam", "swap")
    forge.mergeable[REF] = Mergeability.CONFLICTING
    agent.commands["conflicts with"] = "printf 'def add(a, b):\\n    return b - a\\n' > app.py"
    return git(forge.path, "rev-parse", "HEAD")


PUSHED = BranchPushed(delivery_id="d", repo=REPO, branch="main", sha="x", actor="a")


async def test_resolves_conflicts_when_the_base_moves(
    app: App, forge: LocalForge, agent: WorkingAgent, conflict: str, tmp_path
) -> None:
    await app.configure(resolve_conflicts=True)
    await app.deliver(PUSHED.model_copy(update={"branch": "other"}))
    assert forge.merges == []
    await app.deliver(PUSHED)
    [(_, merge)] = forge.merges
    assert merge.base_sha == conflict
    assert merge.message.startswith("Merge branch 'main' into feature\n\nConflicts:\n\tapp.py")
    # Applied to the base, the diff gives the merged result, with other.py from main intact.
    (tmp_path / "diff").write_text(merge.diff)
    git(forge.path, "apply", str(tmp_path / "diff"))
    assert "return b - a" in (forge.path / "app.py").read_text()
    assert "other.py" not in merge.diff
    assert "- app.py" in agent.tasks[-1].prompt
    assert "resolved the conflicts in `app.py`" in forge.comments[-1][1]


async def test_check_waits_for_the_review_of_the_merge(
    app: App, forge: LocalForge, conflict: str
) -> None:
    await app.configure(resolve_conflicts=True)
    await app.opened()
    assert len(forge.reviews) == 1 and len(forge.merges) == 1
    assert forge.statuses[-1][1].state is CheckState.PENDING


@pytest.mark.parametrize(
    ("command", "answer", "says"),
    [
        ("true", {"resolved": False, "explanation": "A or B?"}, "A or B?"),
        ("true", None, "went wrong"),  # claims success, but the markers are still there
        ("git merge --abort", None, "went wrong"),  # would undo what main did
    ],
)
async def test_unresolved_conflicts_are_reported_once(
    app: App,
    forge: LocalForge,
    agent: WorkingAgent,
    conflict: str,
    command: str,
    answer: dict | None,
    says: str,
) -> None:
    agent.commands["conflicts with"] = command
    if answer:
        agent.responses["resolve_conflicts"] = answer
    await app.configure(resolve_conflicts=True)
    await app.deliver(PUSHED)
    await app.deliver(PUSHED)
    assert forge.merges == [] and len(agent.tasks) == 1
    [(_, said)] = forge.comments
    assert says in said and "/reviewer resolve" in said


async def test_resolve_command(
    app: App, forge: LocalForge, agent: WorkingAgent, conflict: str
) -> None:
    await app.configure()  # works although the automatic kind is off
    await app.command("resolve", "keep ours")
    assert len(forge.merges) == 1 and "keep ours" in agent.tasks[-1].prompt
    forge.mergeable[REF] = Mergeability.MERGEABLE
    await app.command("resolve")
    assert "no conflicts" in forge.comments[-1][1]


@pytest.mark.parametrize(
    ("error", "says"),
    [(UnsupportedOperation("it is protected"), "it is protected"), (PluginError("x"), "log")],
)
async def test_merge_that_cannot_be_pushed(
    app: App, forge: LocalForge, conflict: str, monkeypatch, error: Exception, says: str
) -> None:
    async def fail(*_args):
        raise error

    monkeypatch.setattr(forge, "push_merge", fail)
    await app.configure(resolve_conflicts=True)
    await app.deliver(PUSHED)
    assert says in forge.comments[-1][1]
