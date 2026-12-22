from __future__ import annotations

import pytest

from reviewbyrobot.db.models import utcnow
from reviewbyrobot.domain import AgentResult
from reviewbyrobot.environment import Environments
from reviewbyrobot.plugin_settings import PluginSettings
from reviewbyrobot.repo_config import InvalidConfig, parse
from reviewbyrobot.review_settings import Autofix
from reviewbyrobot.variables import InvalidVariables, Variables, env_file, parse_env, redact
from tests.conftest import FINDING, REF, REPO, LocalForge
from tests.test_environment import CONFIG, commit, look_inside, snapshots
from tests.test_fixes import App, WorkingAgent
from tests.test_fixes import agent as agent

SECRET = "it's $HOME, s3cret"
WITH_FILE = CONFIG.replace("environment:\n", "environment:\n  env_file: .env\n")


@pytest.fixture
def saved(sessions) -> PluginSettings:
    return PluginSettings(sessions, "a key")


@pytest.fixture
def variables(saved: PluginSettings) -> Variables:
    return Variables(saved)


@pytest.fixture
def app(sessions, plugins, forge, saved) -> App:
    return App(sessions, plugins, saved)


def test_reading_an_env_file() -> None:
    text = "# keys\nexport A=1\n\nB='two words'\nC=\"x\\ny\" # why\nD=$A\nEMPTY=\n"
    assert parse_env(text) == {"A": "1", "B": "two words", "C": "x\ny", "D": "$A", "EMPTY": ""}


@pytest.mark.parametrize(
    ("text", "says"),
    [("A=1\nhunter22", "Line 2"), ("a.b=hunter22", "line 1"), ("# none", "at least one")],
)
def test_mistakes_in_an_env_file_do_not_show_values(text: str, says: str) -> None:
    with pytest.raises(InvalidVariables, match=says) as raised:
        parse_env(text)
    assert "hunter22" not in str(raised.value)


def test_what_we_write_can_be_read() -> None:
    values = {"A": SECRET, "B": "two\nlines", "C": "postgres://u:p@db/x", "D": ""}
    assert parse_env(env_file(values)) == values


def test_redact() -> None:
    values = {
        "KEY": "abcdefgh",
        "LONGER": "abcdefgh-ijk",
        "PORT": "3306",
        "PEM": "BEGIN\nMIIabcdef",
    }
    data = {"said": ["abcdefgh-ijk and abcdefgh on 3306", 5], "pem": "  MIIabcdef"}
    assert redact(data, values) == {"said": ["[LONGER] and [KEY] on 3306", 5], "pem": "  [PEM]"}


@pytest.mark.parametrize("path", ["/etc/x", "../x", "a/../../x", "a b", "$(x)"])
def test_env_file_is_inside_the_repository(path: str) -> None:
    with pytest.raises(InvalidConfig):
        parse(f"environment: {{ env_file: '{path}' }}")


async def test_the_apps_commands_get_them(sessions, plugins, forge, saved, variables) -> None:
    config = WITH_FILE.replace('["test ! -e broken"', "['printf %s \"$KEY\" > ../seen'")
    for branch in ("main", "feature"):
        commit(forge, branch, config=config)
    await variables.add(REPO, env_file({"KEY": SECRET}))
    environments = Environments(sessions, plugins, saved)
    async with environments.open(forge.pull_requests[REF]) as app:
        assert await app.start(), app.problem
        space = app.space
        assert (await space.read_file("seen")).decode() == SECRET
        assert parse_env((await space.read_file("repo/.env")).decode()) == {"KEY": SECRET}
        loaded = await space.execute('cd repo && . ../app.env && printf %s "$KEY"')
        assert loaded.stdout == SECRET
        assert "KEY" in app.for_agent() and SECRET not in app.for_agent()
        # They stay out of commits, and out of what the app's commands print.
        assert (await space.execute("cd repo && git status --porcelain")).stdout == ""
        assert await space.attempt('echo "<$KEY>"') == (0, "<[KEY]>\n")
        assert await space.execute_own('echo "<$KEY>"') == "<[KEY]>\n"


async def test_changes_reach_apps_that_are_set_up(
    sessions, plugins, forge, saved, variables, app: App
) -> None:
    for branch in ("main", "feature"):
        commit(forge, branch, config=WITH_FILE)
    environments, pr = Environments(sessions, plugins, saved), forge.pull_requests[REF]
    await variables.add(REPO, "KEY=first-value")
    await look_inside(environments, plugins, pr, "true")
    before = (await environments.row(REPO)).snapshot_key
    await variables.add(REPO, "KEY=second-value")
    # The old snapshot is good enough to start from, but not with the old value.
    assert "second-value" in await look_inside(environments, plugins, pr, "cat app.env")
    await app.settings.set_enabled(REPO, True)
    while await app.queue.run_one():
        pass
    assert (await environments.row(REPO)).snapshot_key != before and snapshots(plugins) == 1
    await variables.remove(REPO, "KEY")
    assert await look_inside(environments, plugins, pr, "cat app.env") == ""


async def test_tracked_env_file_is_left_alone(sessions, plugins, forge, saved, variables) -> None:
    for branch in ("main", "feature"):
        commit(forge, branch, config=WITH_FILE, **{".env": "A=1\n"})
    await variables.add(REPO, "KEY=first-value")
    async with Environments(sessions, plugins, saved).open(forge.pull_requests[REF]) as app:
        assert not await app.start()
        assert "file of the repository" in app.problem
        assert await app.space.read_file("repo/.env") == b"A=1\n"


async def test_values_stay_out_of_comments_and_commits(
    app: App, forge: LocalForge, agent: WorkingAgent, variables: Variables
) -> None:
    await variables.add(REPO, "KEY=hunter22hunter22\nKNOWN=def add(a, b):")
    body = "It logs hunter22hunter22."
    agent.responses["review"]["findings"] = [
        {**FINDING, "title": "Subtracts", "body": body},
        {**FINDING, "title": "Undocumented"},
    ]
    agent.commands["Undocumented"] = "echo 'key = \"hunter22hunter22\"' >> app.py"
    agent.commands["Subtracts"] = "echo 'def add(a, b): return a + b' >> app.py"
    await app.configure(autofix=Autofix.ALL)
    await app.opened()
    assert any("It logs [KEY]." in text for _, text in forge.comments)
    assert not any("hunter22" in text for _, text in forge.comments)
    [(_, [patch])] = forge.pushes  # what the repository has already is no secret
    assert "return a + b" in patch.mbox and "hunter22" not in patch.mbox


async def test_result_without_variables_is_untouched(variables: Variables) -> None:
    assert await variables.version(REPO) == ""
    await variables.add(REPO, "KEY=x")
    assert list(await variables.saved(REPO)) == ["KEY"]
    assert (await variables.saved(REPO))["KEY"] <= utcnow()
    assert AgentResult(ok=True, output={"a": 1}).output == redact({"a": 1}, {"KEY": "long enough"})
