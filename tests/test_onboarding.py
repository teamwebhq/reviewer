from __future__ import annotations

import pytest

import reviewbyrobot.onboarding as onboarding
from reviewbyrobot.domain import AgentResult, Permission
from reviewbyrobot.environment import Environments
from reviewbyrobot.onboarding import TRIES, Onboarding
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
