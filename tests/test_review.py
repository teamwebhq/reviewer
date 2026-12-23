from __future__ import annotations

import asyncio

import pytest

from reviewbyrobot.app import register_handlers
from reviewbyrobot.cleanup import Cleanup
from reviewbyrobot.commands import Commands
from reviewbyrobot.conflicts import Resolver
from reviewbyrobot.domain import (
    CheckState,
    Permission,
    Skill,
)
from reviewbyrobot.environment import Environments
from reviewbyrobot.events import CommandIssued, PullRequestChanged
from reviewbyrobot.explain import Explainer
from reviewbyrobot.findings import Findings
from reviewbyrobot.fixes import Fixer
from reviewbyrobot.jobs import JobQueue
from reviewbyrobot.onboarding import Onboarding
from reviewbyrobot.plugins.interfaces import PluginError
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.replies import Replier
from reviewbyrobot.review import MAX_LOOKS, Reviewer, ReviewFailed
from reviewbyrobot.review_settings import (
    DEFAULTS,
    Kind,
    Pickiness,
    ReviewSettings,
    ReviewSettingsStore,
)
from tests.conftest import FINDING, REF, REPO, LocalForge, WatchingAgent
from tests.test_environment import commit


async def test_review(
    reviewer: Reviewer, plugins: Plugins, forge: LocalForge, agent: WatchingAgent
) -> None:
    review = await reviewer.review(REF)
    assert review
    # Only what the PR changed, although main has moved on.
    assert "+    return a - b" in agent.diff and "other.py" not in agent.diff
    [(_, summary, [finding])] = forge.reviews
    assert summary.startswith("Changes add.")
    assert finding.file == "app.py"
    assert review.findings[0].thread_id == forge.comments[0][0].thread.id  # type: ignore[union-attr]
    assert [s.state for _, s in forge.statuses] == [CheckState.RUNNING, CheckState.NEUTRAL]
    assert forge.statuses[-1][1].title == "1 open finding"
    assert await plugins.sandbox.list(labels={}) == []


async def test_looks_again_until_nothing_is_new(
    reviewer: Reviewer, forge: LocalForge, agent: WatchingAgent
) -> None:
    second = {**FINDING, "title": "Second"}
    agent.more = [{"summary": "Two problems.", "findings": [second]}]
    review = await reviewer.review(REF)
    assert review and (review.model, review.cost_usd, review.summary) == (
        "fake-1",
        1.0,
        "Changes add.",
    )
    assert "Second" not in agent.looks[0] and "Subtracts" in agent.looks[0]
    assert "Second" in agent.looks[1] and len(agent.looks) == 2
    [(_, _, findings)] = forge.reviews
    assert [f.title for f in findings] == ["Subtracts", "Second"]
    # One that never stops finding things has to stop, too, and what isn't shown doesn't count.
    agent.more = [{"summary": "x", "findings": [{**FINDING, "title": str(n)}]} for n in range(9)]
    await reviewer.review(REF, force=True)
    assert len(agent.looks) == 2 + MAX_LOOKS - 1
    agent.more = [{"summary": "x", "findings": [{**FINDING, "severity": 1}]}] * 9
    await reviewer.review(REF, force=True)
    assert len(agent.looks) == 2 + MAX_LOOKS


async def test_a_failed_second_look_loses_nothing(
    reviewer: Reviewer, forge: LocalForge, agent: WatchingAgent
) -> None:
    agent.more = [None]
    assert await reviewer.review(REF)
    assert len(forge.reviews[0][2]) == 1


async def test_a_commit_is_reviewed_once_unless_forced(
    reviewer: Reviewer, forge: LocalForge, agent: WatchingAgent
) -> None:
    assert await reviewer.review(REF)
    assert await reviewer.review(REF) is None
    assert len(forge.reviews) == 1
    assert "earlier versions" not in agent.tasks[0].prompt
    assert await reviewer.review(REF, force=True)
    assert "1. app.py:2 Subtracts" in agent.tasks[1].prompt

    agent.responses["review"] = {"summary": "Nothing new.", "findings": []}
    assert await reviewer.review(REF, force=True)
    status = forge.statuses[-1][1]
    assert (status.state, status.title) == (CheckState.NEUTRAL, "2 open findings")


@pytest.mark.parametrize("finishes", [False, True])
async def test_a_push_starts_the_review_again(
    reviewer: Reviewer, plugins, forge: LocalForge, agent: WatchingAgent, monkeypatch, finishes
) -> None:
    monkeypatch.setattr("reviewbyrobot.outdated.CHECK_S", 0.05)
    first, run, stopped = forge.pull_requests[REF].head_sha, agent.run, []

    async def pushed_meanwhile(sandboxes, sandbox, task):
        if forge.pull_requests[REF].head_sha == first:
            commit(forge, "feature", more="1")
            if not finishes:
                try:
                    await asyncio.sleep(30)
                finally:
                    stopped.append(True)
        return await run(sandboxes, sandbox, task)

    monkeypatch.setattr(agent, "run", pushed_meanwhile)
    review = await reviewer.review(REF)
    head = forge.pull_requests[REF].head_sha
    assert review and review.head_sha == head != first
    assert len(forge.reviews) == 1 and stopped == ([] if finishes else [True])
    assert [s.title for _, s in forge.statuses] == [
        "Reviewing",
        "Stopped: there is a newer commit",
        "Reviewing",
        "1 open finding",
    ]
    assert await reviewer.review(REF) is None  # what the push itself asks for
    assert await plugins.sandbox.list(labels={}) == []


async def test_not_knowing_whether_it_moved_does_not_stop_a_review(
    reviewer: Reviewer, forge: LocalForge, monkeypatch
) -> None:
    get, asked = forge.get_pull_request, []

    async def down_later(ref):
        asked.append(ref)
        if len(asked) > 1:
            raise PluginError("down")
        return await get(ref)

    monkeypatch.setattr(forge, "get_pull_request", down_later)
    assert await reviewer.review(REF)
    assert len(asked) > 1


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
    explainer, onboarding = Explainer(sessions, plugins), Onboarding(sessions, plugins)
    register_handlers(
        queue,
        plugins,
        reviewer,
        Replier(sessions, plugins),
        Fixer(sessions, plugins),
        Resolver(sessions, plugins),
        settings,
        Environments(sessions, plugins),
        explainer,
        Cleanup(sessions, plugins),
        onboarding,
        Commands(sessions, plugins, queue, explainer, onboarding),
    )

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
    assert await deliver(changed("updated", by_self=True)) == 1  # nothing was reviewed before
    assert await deliver(changed("opened")) == 0
    assert await deliver(changed("updated")) == 0  # the same commit
    assert await deliver(command("review")) == 0  # alice can only read
    forge.permissions[(REPO, "alice")] = Permission.WRITE
    assert await deliver(command("review")) == 1
    assert await deliver(command("dance")) == 0
    await settings.set_enabled(REPO, False)
    assert await deliver(command("review")) == 0


async def test_next_review_settles_and_remembers(
    sessions, reviewer: Reviewer, forge: LocalForge, agent: WatchingAgent
) -> None:
    other = {**FINDING, "title": "No tests"}
    wrong = {**FINDING, "title": "Wrong"}
    agent.responses["review"]["findings"] = [FINDING, other, wrong]
    review = await reviewer.review(REF)
    assert review
    findings = Findings(sessions)
    await findings.dismiss(review.findings[2], "minus is intended")

    agent.responses["review"] = {"summary": "Better.", "findings": [], "fixed_earlier": [2, 9]}
    assert await reviewer.review(REF, force=True)
    text = agent.tasks[1].prompt
    assert "1. app.py:2 Subtracts\n2. app.py:2 No tests\n" in text
    assert "- app.py:2 Wrong (because: minus is intended)" in text
    assert [f.status for f in await findings.of(REF)] == ["open", "fixed", "dismissed"]
    assert [t.id for t in forge.resolved] == [review.findings[1].thread_id]
    assert forge.statuses[-1][1].title == "1 open finding"

    # Another pull request in the repository learns from the dismissal only.
    second = REF.model_copy(update={"number": 2})
    forge.pull_requests[second] = forge.pull_requests[REF].model_copy(update={"ref": second})
    assert await reviewer.review(second)
    text = agent.tasks[2].prompt
    assert "- Wrong (because: minus is intended)" in text and "Subtracts" not in text


async def test_report_link_waits_for_the_report(
    sessions, plugins: Plugins, forge: LocalForge
) -> None:
    url = "https://rbr.test"
    queue, settings = JobQueue(sessions), ReviewSettingsStore(sessions)
    reviewer = Reviewer(sessions, plugins, url)
    explainer = Explainer(sessions, plugins, public_url=url)
    onboarding = Onboarding(sessions, plugins)
    register_handlers(
        queue,
        plugins,
        reviewer,
        Replier(sessions, plugins),
        Fixer(sessions, plugins),
        Resolver(sessions, plugins),
        settings,
        Environments(sessions, plugins),
        explainer,
        Cleanup(sessions, plugins),
        onboarding,
        Commands(sessions, plugins, queue, explainer, onboarding),
    )
    await settings.set_enabled(REPO, True)
    explain = explainer.explain

    async def watched(ref) -> None:
        assert not links()  # reviewed, but the report is still being written
        await explain(ref)

    explainer.explain = watched  # type: ignore[method-assign]

    def links() -> list[str]:
        return [body for _, body in forge.comments if f"{url}/report/" in body]

    async def deliver(head: str) -> None:
        event = PullRequestChanged(
            delivery_id=head, pr=REF, action="updated", actor="a", head_sha=head
        )
        await queue.enqueue("forge_event", {"event": event.model_dump(mode="json")})
        while await queue.run_one():
            pass

    await deliver("x")
    assert len(links()) == 1
    assert links()[0].startswith("**[Read my report on this PR](https://rbr.test/report/")
    commit(forge, "feature", more="1")
    head = forge.pull_requests[REF].head_sha[:7]
    await deliver("y")
    # Not posted again, but edited, so that people can see how the new review is going.
    refs = {ref.id for ref, body in forge.comments if f"{url}/report/" in body}
    assert len(refs) == 1
    _, running, done = links()
    assert f"I'm reviewing this again**, now at `{head}`" in running
    assert f"Last reviewed at `{head}`" in done
