from __future__ import annotations

import pytest

import reviewbyrobot.app_check as app_check
import reviewbyrobot.explain as explain
from reviewbyrobot.app_check import AppCheck
from reviewbyrobot.domain import AgentResult, AgentUsage
from reviewbyrobot.explain import numbered, parse_diff
from reviewbyrobot.projections import compare, compose_services, dependencies, flask_routes
from reviewbyrobot.reports import Reports
from reviewbyrobot.screenshots import Shot
from tests.conftest import REF, LocalForge, report_page
from tests.test_environment import CONFIG, ROUTES, commit
from tests.test_fixes import App, WorkingAgent
from tests.test_fixes import agent as agent
from tests.test_fixes import app as app

STEP = {"title": "Swap <it>", "explanation": "Now `add` subtracts.", "hunks": ["H1", "H99"]}
TOUR = {"overview": "It changes add.", "before": "Added.", "after": "Subtracts."}
TOUR |= {"steps": [STEP], "check": ["Is that wanted?"]}
EXPLORATION = {
    "summary": "It works.",
    "steps": [{"title": "Open it", "detail": "Fine.", "result": "works", "picture": "a.png"}],
    "suggestions": [
        {"title": "Bigger button", "detail": "Hard to hit.", "where": "/", "about_change": False}
        | {"picture": "../../etc/passwd"}
    ],
}


@pytest.fixture(autouse=True)
def browser(monkeypatch: pytest.MonkeyPatch) -> None:
    async def take(space, config, name):
        return {"/": Shot("/", 200, name.encode(), "0.png")}

    async def nothing(*_args):
        pass

    async def prepare(space, config, pictures):
        await space.write_file(f"{pictures}/a.png", b"picture")

    monkeypatch.setattr(app_check, "take", take)
    monkeypatch.setattr("reviewbyrobot.environment.install_browser", nothing)
    monkeypatch.setattr(explain, "prepare_browser", prepare)


async def page(app: App) -> tuple[int, str]:
    shown = await report_page(app.sessions, app.plugins).page(REF)
    return shown.status_code, bytes(shown.body).decode()


async def test_report(app: App, agent: WorkingAgent, forge: LocalForge, plugins) -> None:
    config = CONFIG + ROUTES + "projections: {custom: [{name: Flags, command: cat ../running-x}]}"
    extra = {"requirements.txt": "flask==3.1\n"}
    commit(forge, "main", config=config)
    commit(forge, "feature", config=config, **extra)
    agent.responses |= {"walkthrough": TOUR, "explore": EXPLORATION}
    await app.configure(explain=True, explore=True)
    await app.opened()
    kinds = [t.kind.value for t in agent.tasks]
    assert kinds[0] == "review" and sorted(kinds[1:]) == ["explore", "walkthrough"]
    [tour] = [t for t in agent.tasks if t.kind.value == "walkthrough"]
    assert "already" in tour.prompt and "- Undocumented\n" in tour.prompt
    assert "Dependencies, added: flask (requirements.txt)" in tour.prompt
    status, html = await page(app)
    assert status == 200
    assert "Swap &lt;it&gt;" in html and "<code>add</code>" in html
    assert '<span class="add">+    return a - b' in html
    assert "Bigger button" in html and "It works." in html
    assert "flask (requirements.txt)" in html
    assert "Could not be compared" in html  # the command failed, which is not the end of it
    assert "Reviewed " in html and "Finished explaining the change" in html
    assert b"picture" in [data for data, _ in plugins.store.objects.values()]
    assert "passwd" not in html


async def test_one_part_may_fail(app: App, agent: WorkingAgent, forge: LocalForge) -> None:
    agent.responses["walkthrough"] = TOUR
    await app.configure(explain=True, explore=True)
    await app.opened()
    _, html = await page(app)
    assert "It changes add." in html
    assert "doesn&#39;t say how to start the app" in html
    del agent.responses["walkthrough"]
    commit(forge, "feature", more="1")
    await app.opened()
    _, html = await page(app)
    assert "The explanation could not be made" in html


async def test_second_attempt(app: App, agent: WorkingAgent, monkeypatch) -> None:
    agent.responses["walkthrough"] = TOUR
    run, failures = agent.run, [1]

    async def flaky(sandboxes, sandbox, task):
        if task.kind.value == "walkthrough" and failures:
            failures.pop()
            return AgentResult(ok=False, error="bad form", usage=AgentUsage(cost_usd=1))
        return await run(sandboxes, sandbox, task)

    monkeypatch.setattr(agent, "run", flaky)
    await app.configure(explain=True)
    await app.opened()
    _, html = await page(app)
    assert "It changes add." in html and "$1.50" in html  # with the second look of the review


async def test_link_is_posted_and_stays(app: App, plugins, forge: LocalForge) -> None:
    from reviewbyrobot.environment import Environments

    check = AppCheck(app.sessions, plugins, "https://reviewer.example")
    pr = forge.pull_requests[REF]
    for _ in range(2):
        async with Environments(app.sessions, plugins).open(pr) as running:
            await check.look_and_report(running, pr)
    link = await Reports(app.sessions).link(REF, "https://reviewer.example")
    # The address has a comment of its own once the report is ready (test_review), not this one.
    assert not any("Read my report" in body for _, body in forge.comments)
    assert (await app.findings.check_status(REF)).details_url == link
    assert await Reports(app.sessions).find("guess") is None


def test_diff() -> None:
    diff = """\
diff --git a/a.py b/a.py
index 1..2 100644
--- a/a.py
+++ b/a.py
@@ -1,2 +1,2 @@ def x
-old
+new
@@ -9 +9,2 @@
 same
+more
diff --git a/old.txt b/new.txt
similarity index 100%
rename from old.txt
rename to new.txt
diff --git a/gone b/gone
deleted file mode 100644
--- a/gone
+++ /dev/null
@@ -1 +0,0 @@
-x
diff --git a/i.png b/i.png
new file mode 100644
Binary files /dev/null and b/i.png differ
"""
    files = parse_diff(diff)
    assert [(f["path"], f["status"], [h["id"] for h in f["hunks"]]) for f in files] == [
        ("a.py", "changed", ["H1", "H2"]),
        ("new.txt", "renamed", []),
        ("gone", "deleted", ["H3"]),
        ("i.png", "added", []),
    ]
    assert files[0]["hunks"][1]["line"] == 9
    assert "--- H2, from line 9\n same\n+more\n" in numbered(files)


def test_projections() -> None:
    old = dependencies("requirements.txt", "Flask==3.0 \\\n    --hash=sha256:1\nold\n-r base.txt\n")
    new = dependencies("requirements.txt", "flask==3.1  # why\nnew>=1; python_version>'3'\n")
    [result] = compare({"D": old}, {"D": new})
    assert [e["key"] for e in result["added"]] == ["new (requirements.txt)"]
    assert [e["key"] for e in result["removed"]] == ["old (requirements.txt)"]
    assert result["changed"][0]["attrs"] == [
        {"name": "version", "before": "==3.0", "after": "==3.1"}
    ]
    [service] = compose_services(
        "compose.yml", "services: {db: {image: x, ports: [1], env: {A: b}}}"
    )
    assert service.attrs == {"image": "x", "ports": "[1]", "env A": "b"}
    assert "problem" in compare({}, {"T": []})[0]
    output = """noise
Endpoint  Methods    Rule
--------  ---------  -----------
item      GET, POST  /items/<id>
"""
    [route] = flask_routes(output)
    assert route.key == "/items/<id>"
    assert route.attrs == {"methods": "GET, POST", "endpoint": "item"}
    with pytest.raises(ValueError):
        flask_routes("no")


async def test_says_it_is_still_working(app: App) -> None:
    from reviewbyrobot.explain import Explainer

    await app.configure(explain=True, explore=True)
    await Explainer(app.sessions, app.plugins).announce(REF)
    shown = await report_page(app.sessions, app.plugins).page(REF, for_agent="https://x/a.md")
    html = bytes(shown.body).decode()
    assert "still working on this report: reviewing the code, writing the explanation and " in html
    assert 'class="sections"' not in html  # nothing in them yet
    assert "data-copy" not in html.split('<form class="ask"')[0]  # nothing to hand over yet
    await app.opened()
    _, html = await page(app)
    assert "still working" not in html and 'class="sections"' in html


async def test_says_that_it_is_reviewing_again(
    app: App, agent: WorkingAgent, forge: LocalForge, monkeypatch
) -> None:
    await app.configure()
    await app.opened()
    old = forge.pull_requests[REF].head_sha
    _, html = await page(app)
    assert "Reviewing again" not in html and "new commits" not in html

    commit(forge, "feature", more="1")
    new = forge.pull_requests[REF].head_sha
    run, seen = agent.run, []

    async def watched(sandboxes, sandbox, task):
        seen.append((await page(app))[1])
        return await run(sandboxes, sandbox, task)

    monkeypatch.setattr(agent, "run", watched)
    await app.opened()
    assert "Reviewing again" in seen[0] and "data-working" in seen[0]
    assert f"There are new commits, up to <code>{new[:7]}</code>" in seen[0]
    assert f"those from <code>{old[:7]}</code>" in seen[0]
    assert f"Started reviewing {new[:7]}" in seen[0]
    _, html = await page(app)
    assert "Reviewing again" not in html and "new commits" not in html


async def test_says_that_new_commits_could_not_be_reviewed(
    app: App, agent: WorkingAgent, forge: LocalForge
) -> None:
    from reviewbyrobot.review import Reviewer, ReviewFailed

    await app.configure()
    await app.opened()
    commit(forge, "feature", more="1")
    agent.responses["review"] = {}
    with pytest.raises(ReviewFailed):
        await Reviewer(app.sessions, app.plugins).review(REF)
    _, html = await page(app)
    assert "but I couldn&#39;t review them" in html or "but I couldn't review them" in html
