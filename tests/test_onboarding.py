from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

import reviewbyrobot.onboarding as onboarding
from reviewbyrobot.domain import AgentResult, Permission
from reviewbyrobot.environment import Environments
from reviewbyrobot.onboarding import TRIES, Onboarding
from reviewbyrobot.plugins.interfaces import PluginError
from reviewbyrobot.repo_config import parse
from reviewbyrobot.screenshots import Shot
from reviewbyrobot.workspace import execute
from tests.conftest import REF, REPO, LocalForge
from tests.test_environment import commit
from tests.test_fixes import App, WorkingAgent
from tests.test_fixes import agent as agent
from tests.test_fixes import app as app

GOOD = "environment: { setup: echo x > made, start: test -e made, test: test -e app.py }\n"
BAD_START = "environment: { start: echo no database; exit 3 }\n"
BAD_TEST = "environment: { start: 'true', test: echo one failed; exit 1 }\n"
ANSWER = {"written": True, "explanation": "It uses `made`."}


@pytest.fixture
def drafts(agent: WorkingAgent, monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """The files that the agent writes, one after the other. None leaves it as it is."""
    files: list[str | None] = []

    async def run(sandboxes, sandbox, task) -> AgentResult:
        agent.tasks.append(task)
        text = files.pop(0)
        if text is not None:
            put = f"cd repo && cat >.reviewer.yml <<'E'\n{text}E\necho junk > junk; echo >> app.py"
            await execute(sandboxes, sandbox, put)
        return AgentResult(ok=True, output=agent.responses.get("draft", ANSWER))

    monkeypatch.setattr(agent, "run", run)
    return files


def test_the_example_is_valid() -> None:
    config = parse(onboarding.PROMPT.split("```yaml\n")[1].split("```")[0])
    assert config.app and config.projections.flask_routes


async def ask(app: App, forge: LocalForge) -> dict:
    forge.permissions[(REPO, "alice")] = Permission.WRITE
    await app.configure()
    await app.command("init")
    draft = (await Environments(app.sessions, None).row(REPO)).draft  # type: ignore[arg-type]
    assert draft
    return draft


async def test_proposes_what_works(app: App, forge: LocalForge, plugins, drafts) -> None:
    drafts.append(GOOD)
    draft = await ask(app, forge)
    [(patch, body)] = forge.proposals
    assert "+++ b/.reviewer.yml" in patch.mbox
    assert "junk" not in patch.mbox and "app.py b/" not in patch.mbox
    assert "Setup works" in body and "The tests pass." in body and "doesn't work" not in body
    assert draft["state"] == "proposed" and draft["url"].startswith("https://forge.example/")
    assert draft["url"] in forge.comments[-1][1] and forge.comments[-1][0].pr == REF
    assert await plugins.sandbox.list(labels={}) == []


async def test_repairs_its_draft(app: App, forge: LocalForge, agent, drafts) -> None:
    drafts += ["environment: { sturt: x }\n", BAD_START, GOOD]
    assert (await ask(app, forge))["state"] == "proposed"
    prompts = [t.prompt for t in agent.tasks]
    assert "this went wrong" not in prompts[0]
    assert "isn't valid" in prompts[1] and "sturt" in prompts[1]
    assert "no database" in prompts[2]


async def test_proposes_an_app_whose_tests_fail_and_says_so(
    app: App, forge: LocalForge, agent, drafts
) -> None:
    drafts += [BAD_TEST, None]  # it looks into it, and the file isn't to blame
    assert (await ask(app, forge))["state"] == "proposed"
    assert "one failed" in agent.tasks[1].prompt
    assert "What doesn't work yet: The tests fail." in forge.proposals[0][1]


async def test_does_not_propose_what_does_not_start(
    app: App, forge: LocalForge, agent, drafts
) -> None:
    needs = [{"name": "API_KEY", "why": "the shop"}]
    agent.responses["draft"] = {**ANSWER, "variables": needs}
    drafts += [f"{BAD_START}# {n}\n" for n in range(9)]
    draft = await ask(app, forge)
    assert draft["state"] == "failed" and forge.proposals == []
    assert len(agent.tasks) == TRIES
    assert "It needs `API_KEY` (the shop)." in draft["text"] and "failed" in draft["text"]
    assert "API_KEY" in forge.comments[-1][1]


async def test_nothing_to_run(app: App, forge: LocalForge, agent, drafts) -> None:
    drafts.append(None)
    agent.responses["draft"] = {"written": False, "explanation": "It is only text."}
    assert (await ask(app, forge))["text"] == "It is only text."


async def test_there_is_one_already(app: App, forge: LocalForge, agent, drafts) -> None:
    commit(forge, "main", config=GOOD)
    assert "already" in (await ask(app, forge))["text"]
    assert agent.tasks == []


async def test_needs_permission(app: App, forge: LocalForge, agent, drafts) -> None:
    forge.permissions[(REPO, "alice")] = Permission.READ
    await app.configure()
    await app.command("init")
    assert agent.tasks == [] and forge.proposals == []


async def test_a_crash_is_visible(app: App, forge: LocalForge, drafts) -> None:
    draft = await ask(app, forge)  # the agent has nothing to write
    assert draft["state"] == "failed" and "Something went wrong" in draft["text"]


async def test_pages(app: App, forge: LocalForge, drafts, monkeypatch) -> None:
    async def take(space, config, name):
        return {"/": Shot("/", 200, b""), "/broken": Shot("/broken", 500, b"")}

    monkeypatch.setattr(onboarding, "take", take)
    routes = "preview: { port: 1, screenshots: { routes: [/, /broken, /gone] } }\n"
    drafts += [GOOD + routes, None]
    await ask(app, forge)
    [(_, body)] = forge.proposals
    assert "Pictures can be taken of `/`." in body
    assert "/broken answers 500, /gone" in body


async def test_begins_once(app: App, plugins, forge: LocalForge, drafts) -> None:
    drafts.append(GOOD)
    for _ in range(2):
        await Onboarding(app.sessions, plugins).begin(REPO)
    while await app.queue.run_one():
        pass
    assert len(forge.proposals) == 1 and forge.comments == []


async def draft_of(app: App) -> dict:
    return (await Environments(app.sessions, None).row(REPO)).draft or {}  # type: ignore[arg-type]


async def test_shows_what_it_is_doing_and_can_be_stopped(
    app: App, plugins, forge: LocalForge, agent, monkeypatch
) -> None:
    monkeypatch.setattr(onboarding, "WATCH_S", 0.05)
    looks = 0

    async def run(sandboxes, sandbox, task) -> AgentResult:
        await asyncio.sleep(30)
        raise AssertionError("it was not stopped")

    async def activity(sandboxes, sandbox) -> list[str]:
        nonlocal looks
        looks += 1
        if looks == 1:
            raise PluginError("not now")  # which is no reason to give up
        return ["$ docker compose build", "$ login hunter2-hunter2"]

    async def boot_with_secret(*args, **kwargs):
        space = await boot(*args, **kwargs)
        return replace(space, variables={"DB_PASSWORD": "hunter2-hunter2"})

    boot = Environments._boot
    monkeypatch.setattr(Environments, "_boot", boot_with_secret)
    monkeypatch.setattr(agent, "run", run)
    monkeypatch.setattr(agent, "activity", activity, raising=False)
    setup = Onboarding(app.sessions, plugins)
    await setup.begin(REPO)
    job = asyncio.create_task(app.queue.run_one())
    async with asyncio.timeout(8):
        while not (draft := await draft_of(app)).get("steps"):  # noqa: ASYNC110
            await asyncio.sleep(0.05)
        assert draft["phase"] == "Try 1 of 3: the agent is writing the file"
        assert draft["steps"] == ["$ docker compose build", "$ login [DB_PASSWORD]"]
        await setup.stop(REPO)
        await job
    assert (await draft_of(app))["state"] == "stopped"
    assert await plugins.sandbox.list(labels={}) == [] and forge.proposals == []


async def test_stopped_before_it_begins(app: App, plugins, agent, drafts) -> None:
    setup = Onboarding(app.sessions, plugins)
    await setup.begin(REPO)
    await setup.stop(REPO)
    await app.queue.run_one()
    assert (await draft_of(app))["state"] == "stopped" and agent.tasks == []


async def test_nothing_left_to_stop(app: App, plugins) -> None:
    setup = Onboarding(app.sessions, plugins)
    await Environments(app.sessions, plugins).set_draft(REPO, "working")  # its job is gone
    await setup.stop(REPO)
    assert (await draft_of(app))["state"] == "stopped"


async def test_remembers_what_went_wrong(app: App, forge, drafts, monkeypatch) -> None:
    seen: list[dict] = []
    update = Environments.update_draft

    async def spy(self, repo, state, draft):
        seen.append(draft)
        return await update(self, repo, state, draft)

    monkeypatch.setattr(Environments, "update_draft", spy)
    monkeypatch.setattr(onboarding, "WATCH_S", 0.01)
    drafts += [BAD_START, GOOD]
    assert (await ask(app, forge))["state"] == "proposed"
    assert any("failed" in problem for draft in seen for problem in draft["tried"])


def unfinished(agent, monkeypatch, *files: str | None) -> None:
    """The agent writes these, one per try, and runs out of time each time."""
    left = list(files)

    async def run(sandboxes, sandbox, task) -> AgentResult:
        agent.tasks.append(task)
        if text := left.pop(0):
            await sandboxes.write_file(sandbox, "repo/.reviewer.yml", text.encode())
        return AgentResult(ok=False, error="claude timed out")

    monkeypatch.setattr(agent, "run", run)


async def test_tries_what_is_there_when_the_time_is_up(app, forge, agent, monkeypatch) -> None:
    unfinished(agent, monkeypatch, GOOD)
    assert (await ask(app, forge))["state"] == "proposed"
    [(patch, body)] = forge.proposals
    assert "echo x > made" in patch.mbox
    assert "didn't get to finish" in body and "The tests pass." in body


async def test_repairs_it_after_the_time_was_up(app, forge, agent, monkeypatch) -> None:
    unfinished(agent, monkeypatch, BAD_START, GOOD)
    assert (await ask(app, forge))["state"] == "proposed"
    assert "no database" in agent.tasks[1].prompt


async def test_proposes_an_earlier_try_that_starts(app, forge, agent, monkeypatch) -> None:
    unfinished(agent, monkeypatch, BAD_TEST, None)
    assert (await ask(app, forge))["state"] == "proposed"
    assert "What doesn't work yet: The tests fail." in forge.proposals[0][1]


async def test_keeps_a_file_that_does_not_work(app, forge, agent, monkeypatch) -> None:
    unfinished(agent, monkeypatch, BAD_START, None)
    draft = await ask(app, forge)
    assert draft["state"] == "failed" and draft["file"] == BAD_START
    assert "timed out" in draft["text"] and "failed" in draft["text"]


async def test_no_time_to_write_anything(app, forge, agent, monkeypatch) -> None:
    unfinished(agent, monkeypatch, None)
    draft = await ask(app, forge)
    assert draft["state"] == "failed" and "timed out" in draft["text"] and not draft["file"]


async def test_says_that_the_tests_take_too_long(app, forge, drafts, monkeypatch) -> None:
    monkeypatch.setattr("reviewbyrobot.environment.TEST_TIMEOUT_S", 0.5)
    drafts += ['environment: { start: "true", test: "exec sleep 20" }\n', None]
    assert (await ask(app, forge))["state"] == "proposed"
    assert "What doesn't work yet: The tests didn't finish within" in forge.proposals[0][1]
