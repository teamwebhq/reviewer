from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

import reviewbyrobot.app_check as app_check
from reviewbyrobot.domain import Mergeability
from reviewbyrobot.environment import Environments
from reviewbyrobot.explain import explore_prompt, tour_prompt
from reviewbyrobot.plugins.interfaces import PluginError
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.plugins.stores import DiskArtifactStore
from reviewbyrobot.repo_config import InvalidConfig, cache_key, parse
from reviewbyrobot.review import Reviewer
from reviewbyrobot.review_settings import Autofix, Policy
from reviewbyrobot.screenshots import Shot
from reviewbyrobot.workspace import execute
from tests.conftest import FINDING, REF, REPO, LocalForge, git
from tests.test_fixes import PUSHED, App, WorkingAgent
from tests.test_fixes import agent as agent
from tests.test_fixes import app as app
from tests.test_fixes import conflict as conflict

# "ran" counts setups: it is outside the checkout, but part of the snapshot.
CONFIG = """\
environment:
  setup: ["echo x >> ../ran", "echo data > made-by-setup", "echo changed > app.py"]
  cache: { key_files: ["deps/**"], max_age: 1d }
  start: ["test ! -e broken", "cp app.py ../running"]
  test: "! grep -q '# adds' app.py"
"""
ROUTES = "preview: { port: 8000, screenshots: { routes: [/, /new, /same] } }\n"


def commit(forge: LocalForge, branch: str, **files: str) -> None:
    """Commit files to a branch, and tell the forge about it."""
    git(forge.path, "checkout", "-q", branch)
    for name, text in files.items():
        path = forge.path / {"config": ".reviewer.yml", "deps": "deps/lock"}.get(name, name)
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
    git(forge.path, "add", ".")
    git(forge.path, "commit", "-qm", "change")
    sha = git(forge.path, "rev-parse", "HEAD")
    git(forge.path, "checkout", "-q", "main")
    field = "base_sha" if branch == "main" else "head_sha"
    forge.pull_requests[REF] = forge.pull_requests[REF].model_copy(update={field: sha})


@pytest.fixture
def environments(sessions, plugins: Plugins) -> Environments:
    return Environments(sessions, plugins)


@pytest.fixture
def configured(forge: LocalForge) -> None:
    """The app is described on main, and the pull request has that too."""
    commit(forge, "main", config=CONFIG)
    commit(forge, "feature", config=CONFIG)


def snapshots(plugins: Plugins) -> int:
    return len(list((plugins.sandbox._base / "snapshots").iterdir()))  # type: ignore[attr-defined]


async def look_inside(environments: Environments, plugins: Plugins, pr, command: str) -> str:
    async with environments.open(pr) as app:
        assert app.problem == ""
        return (await execute(plugins.sandbox, app.space.sandbox, command)).stdout


# --- The file ----------------------------------------------------------------------------


def test_config() -> None:
    config = parse(CONFIG + ROUTES + "review: {anything: goes}\n")
    assert config.app and config.app.cache.max_age == timedelta(days=1)
    assert parse("preview: { port: 1, about: Two apps }").preview.about == "Two apps"
    assert config.routes == ["/", "/new", "/same"]
    assert parse("").app is None
    for bad in ("environment: {strat: x}", "environment: {cache: {max_age: 5}}", "a: [", "- x"):
        with pytest.raises(InvalidConfig):
            parse(bad)


def test_cache_key_follows_key_files_and_setup() -> None:
    env = parse(CONFIG).app
    assert env
    tree = "100644 blob {} \tdeps/a/lock\n100644 blob {} \tapp.py".replace(" \t", "\t")
    key = cache_key(env, tree.format("1", "1"))
    assert cache_key(env, tree.format("1", "2")) == key
    assert cache_key(env, tree.format("2", "1")) != key
    assert cache_key(env.model_copy(update={"setup": ["other"]}), tree.format("1", "1")) != key


# --- Snapshots ---------------------------------------------------------------------------


async def test_setup_runs_once(configured, environments, plugins, forge) -> None:
    pr = forge.pull_requests[REF]
    for _ in range(2):
        inside = await look_inside(
            environments,
            plugins,
            pr,
            "cat ran; cd repo; git status -s; cat made-by-setup app.py; git rev-parse HEAD",
        )
        # The pull request's own code, and what setup made without git noticing it.
        assert inside.startswith("x\ndata\ndef add(a, b):\n    return a - b\n")
        assert inside.endswith(f"{pr.head_sha}\n")
    assert snapshots(plugins) == 1
    assert await plugins.sandbox.list(labels={}) == []


async def test_snapshot_is_renewed_in_the_background(configured, app: App, plugins, forge) -> None:
    await app.configure()
    await app.opened()
    environments = Environments(app.sessions, plugins)
    first = await environments.row(REPO)
    commit(forge, "main", deps="2")
    commit(forge, "feature", more="1")
    await app.opened()
    second = await environments.row(REPO)
    assert second.snapshot != first.snapshot and second.commit != first.commit
    assert snapshots(plugins) == 1  # the old one is gone
    commit(forge, "main", unrelated="1")
    commit(forge, "feature", more="2")
    await app.opened()
    assert (await environments.row(REPO)).snapshot == second.snapshot


async def test_lost_snapshot_is_made_again(configured, environments, plugins, forge) -> None:
    pr = forge.pull_requests[REF]
    await look_inside(environments, plugins, pr, "true")
    row = await environments.row(REPO)
    await plugins.sandbox.delete_snapshot(environments._ready(row).snapshot)
    assert await look_inside(environments, plugins, pr, "cat ran") == "x\n"
    assert (await environments.row(REPO)).snapshot != row.snapshot
    assert await plugins.sandbox.list(labels={}) == []


async def test_failed_setup_is_not_repeated_for_a_while(environments, plugins, forge) -> None:
    bad = CONFIG.replace('"echo x >> ../ran"', '"echo no database; false"')
    commit(forge, "main", config=bad)
    commit(forge, "feature", config=bad)
    for _ in range(2):
        async with environments.open(forge.pull_requests[REF]) as app:
            assert "setup" in app.problem and "no database" in app.output
            assert not await app.start()
    assert snapshots(plugins) == 0


async def test_pull_request_that_adds_the_file(environments, plugins, forge) -> None:
    commit(forge, "feature", config=CONFIG)
    assert await look_inside(environments, plugins, forge.pull_requests[REF], "cat ran") == "x\n"
    assert snapshots(plugins) == 0


# --- What reviews make of it -------------------------------------------------------------


async def test_review_knows_about_the_running_app(configured, app: App, agent, forge) -> None:
    await app.configure()
    await app.opened()
    [task] = agent.tasks
    assert "It is running now" in task.prompt and "cp app.py ../running" in task.prompt
    assert forge.comments == [c for c in forge.comments if c[0].thread]  # nothing to tell people


@pytest.mark.parametrize("on_main", [False, True])
async def test_app_that_does_not_start(configured, app: App, agent, forge, on_main: bool) -> None:
    if on_main:  # before the pull request branched off
        git(forge.path, "checkout", "-q", "feature")
        git(forge.path, "merge", "-q", "main", "-X", "ours", "-m", "m")
        commit(forge, "main", broken="1")
        git(forge.path, "checkout", "-q", "feature")
        git(forge.path, "merge", "-q", "main", "-X", "ours", "-m", "m")
        commit(forge, "feature", more="1")
    else:
        commit(forge, "feature", broken="1")
    await app.configure()
    await app.opened()
    [said] = [body for ref, body in forge.comments if ref.thread is None]
    assert "`test ! -e broken` failed" in said
    assert f"at `{forge.pull_requests[REF].head_sha[:7]}`" in said
    assert ("isn't because of this pull request" in said) == on_main
    assert "could not be started" in agent.tasks[0].prompt
    if not on_main:  # once it is repaired, the comment says so
        git(forge.path, "checkout", "-q", "feature")
        git(forge.path, "rm", "-q", "broken")
        commit(forge, "feature", more="1")
        await app.opened()
        said = [body for ref, body in forge.comments if ref.thread is None]
        assert said[-1].startswith("The app starts")


async def test_invalid_file(app: App, forge: LocalForge) -> None:
    commit(forge, "feature", config="environment: {strat: x}")
    await app.configure()
    await app.opened()
    assert len(forge.reviews) == 1
    assert any("isn't valid: environment.strat" in body for _, body in forge.comments)


@pytest.mark.parametrize("public_url", ["https://reviewer.example/", None])
async def test_screenshots(sessions, plugins, forge, agent, monkeypatch, public_url) -> None:
    async def take(space, config, name):
        running = (await space.read_file("running")).decode()
        pages = {"/": (200, running), "/new": (404 if name == "before" else 200, name)}
        pages["/same"] = (200, "same")
        return {r: Shot(r, status, png.encode(), "0.png") for r, (status, png) in pages.items()}

    async def install(space):
        pass

    monkeypatch.setattr(app_check, "take", take)
    monkeypatch.setattr("reviewbyrobot.environment.install_browser", install)
    commit(forge, "main", config=CONFIG + ROUTES)
    commit(forge, "feature", config=CONFIG + ROUTES)
    await Reviewer(sessions, plugins, public_url).review(REF)
    [said] = [body for ref, body in forge.comments if ref.thread is None]
    assert "`/new` (new)" in said or "`/new` is new" in said
    assert "No difference: `/same`" in said
    assert "Pages that look different: /, /new" in agent.tasks[0].prompt
    if public_url:
        assert said.count('<img src="https://reviewer.example/screenshots/') == 3
        stored = [data for data, _ in plugins.store.objects.values()]
        # What it branched off from, not what main is now.
        assert b"def add(a, b):\n    return a + b\n" in stored
        assert b"def add(a, b):\n    return a - b\n" in stored
    else:
        assert "<img" not in said


# --- Tests before pushing ----------------------------------------------------------------


NO_ADDS = "! grep -q '# adds' app.py"


@pytest.fixture
def tested(configured, agent: WorkingAgent) -> None:
    """The agent names the tests to run, and the repository's own command isn't one of them."""
    agent.responses["fix"]["test_command"] = f"echo ran >> ../tests; touch litter; {NO_ADDS}"


async def test_fix_that_breaks_its_tests_is_not_pushed(tested, app: App, forge) -> None:
    await app.configure(autofix=Autofix.ALL)
    await app.opened()
    [(_, [patch])] = forge.pushes
    assert "return a + b" in patch.mbox and "litter" not in patch.mbox
    assert any("Done. The tests for this pass: `echo ran" in body for _, body in forge.comments)
    assert any("the tests fail with my change" in body for _, body in forge.comments)
    assert (await app.statuses())["Undocumented"] == "open"


async def test_fix_gets_a_second_try_with_the_output(
    tested, app: App, forge, agent: WorkingAgent
) -> None:
    # The first try leaves "# adds" behind, which these tests don't allow.
    agent.commands = {
        "You did this already": "sed -i.bak 's/# adds/# sums/' app.py && rm app.py.bak",
        **agent.commands,
    }
    agent.responses["review"]["findings"] = [{**FINDING, "title": "Undocumented"}]
    await app.configure(autofix=Autofix.ALL)
    await app.opened()
    [(_, [patch])] = forge.pushes
    assert "+# sums" in patch.mbox and "# adds" not in patch.mbox
    assert (await app.statuses())["Undocumented"] == "fixed"
    assert "the tests fail:" in agent.tasks[-1].prompt and NO_ADDS in agent.tasks[-1].prompt


async def test_fix_without_tests_says_so(app: App, forge) -> None:
    config = CONFIG.replace(NO_ADDS, "false")  # all tests: the agent didn't ask for them
    commit(forge, "main", config=config)
    commit(forge, "feature", config=config)
    await app.configure(autofix=Autofix.ALL)
    await app.opened()
    [(_, patches)] = forge.pushes
    assert len(patches) == 2
    assert any("I found no tests that cover this" in body for _, body in forge.comments)


async def test_fix_whose_tests_do_not_finish_is_not_pushed(
    configured, app: App, forge, agent: WorkingAgent, monkeypatch
) -> None:
    monkeypatch.setattr("reviewbyrobot.environment.TEST_TIMEOUT_S", 0.5)
    agent.responses["fix"]["test_command"] = "echo so far; exec sleep 20"
    agent.responses["review"]["findings"] = [{**FINDING, "title": "Subtracts"}]
    await app.configure(autofix=Autofix.ALL)
    await app.opened()
    assert forge.pushes == []
    assert "the tests didn't finish within" in agent.tasks[-1].prompt
    said = [body for _, body in forge.comments if "the tests didn't finish within" in body]
    assert said and "so far" in said[0]


@pytest.fixture
async def merging(app: App, forge, agent: WorkingAgent, conflict: str) -> None:
    """A pull request that conflicts. All tests of the repository fail, but the agent chooses
    what to run."""
    commit(forge, "feature", config="environment: { test: 'false' }\n")
    agent.commands["conflicts with"] = "echo '# adds' > app.py"
    forge.pull_requests[REF] = forge.pull_requests[REF].model_copy(update={"base_sha": conflict})
    forge.mergeable[REF] = Mergeability.CONFLICTING
    await app.configure(resolve_conflicts=True)


@pytest.mark.parametrize(
    "test, pushed, says",
    [
        ("grep -q adds app.py", True, "The tests for this pass: `grep -q adds app.py`"),
        ("", True, "I found no tests that cover this"),
        (NO_ADDS, False, "the tests fail"),
        ("echo so far; exec sleep 20", False, "didn't finish within"),
    ],
)
async def test_merge_runs_the_tests_that_the_agent_names(
    merging, app: App, forge, agent: WorkingAgent, monkeypatch, test, pushed, says
) -> None:
    monkeypatch.setattr("reviewbyrobot.environment.TEST_TIMEOUT_S", 0.5)
    agent.responses["resolve_conflicts"]["test_command"] = test
    await app.deliver(PUSHED)
    assert bool(forge.merges) == pushed
    assert says in forge.comments[-1][1]


async def test_merge_gets_a_second_try_with_the_output(
    merging, app: App, forge, agent: WorkingAgent
) -> None:
    agent.responses["resolve_conflicts"]["test_command"] = f"touch litter; {NO_ADDS}"
    # What the first try resolved is still there, and what the tests left behind isn't.
    again = "test ! -e litter && grep -q adds app.py && echo '# sums' > app.py"
    agent.commands = {"the merge is still in progress": again, **agent.commands}
    await app.deliver(PUSHED)
    [(_, merge)] = forge.merges
    assert "+# sums" in merge.diff and "# adds" not in merge.diff and "litter" not in merge.diff
    assert "the tests fail:" in agent.tasks[-1].prompt


async def test_agents_hear_about_all_apps(environments, forge) -> None:
    about = "environment: { start: 'true' }\npreview: { port: 80, about: The shop is at :81 }\n"
    commit(forge, "feature", config=about)
    pr = forge.pull_requests[REF]
    async with environments.open(pr) as app:
        for text in (
            app.for_agent(),
            explore_prompt(pr, app),
            tour_prompt(pr, app, Policy(), "", ""),
        ):
            assert "The shop is at :81" in text


async def test_disk_store(tmp_path) -> None:
    store = DiskArtifactStore({"root": str(tmp_path / "a")})
    await store.put("x/y.png", b"1", "image/png")
    assert await store.get("x/y.png") == b"1"
    for key in ("nope", "../a.txt", ""):
        with pytest.raises(PluginError):
            await store.get(key)
    await store.put("z.png", b"2", "image/png")
    [(key, at)] = (await store.keys("x/")).items()
    assert key == "x/y.png" and abs(datetime.now(UTC) - at) < timedelta(minutes=1)
    for _ in range(2):  # the second time, it is gone already
        await store.delete(key)
    assert list(await store.keys("")) == ["z.png"]
    with pytest.raises(PluginError):
        await store.delete("../a.txt")
