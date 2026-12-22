"""What people ask for in comments and on the report, and what they hear back."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from reviewbyrobot.app import create_app
from reviewbyrobot.config import Settings
from reviewbyrobot.db.models import ReviewRow
from reviewbyrobot.domain import CommentRef, Permission
from reviewbyrobot.events import CommandIssued
from reviewbyrobot.explain import Exploration
from reviewbyrobot.items import Wanted, parse
from reviewbyrobot.reports import EXPLORATION, WORKING, Reports
from reviewbyrobot.review_settings import ReviewSettings
from tests.conftest import FINDING, REF, REPO, LocalForge, report_page
from tests.test_environment import CONFIG, ROUTES, commit
from tests.test_fixes import App, WorkingAgent, reviewing
from tests.test_fixes import agent as agent
from tests.test_fixes import app as app
from tests.test_fixes import landing as landing
from tests.test_report import browser as browser

TRIED = {
    "summary": "Ordering works.",
    "steps": [
        {"title": "Open it", "detail": "Fine.", "result": "works"},
        {"title": "Order twice", "detail": "Two orders appear.", "result": "problem"},
        {"title": "Go back", "detail": "Hard to say.", "result": "unclear"},
    ],
    "suggestions": [
        {"title": "Bigger button", "detail": "Hard to hit.", "where": "/x", "about_change": True}
    ],
}


@pytest.mark.parametrize(
    ("args", "wanted"),
    [
        ("", Wanted(kinds=("finding",))),
        ("all of it", Wanted(kinds=("finding",))),
        ("the problems and ideas", Wanted(kinds=("problem", "idea"))),
        ("t2, I1 and f3", Wanted(names=("T2", "I1", "F3"))),
        ("T2 T2: keep the label", Wanted(names=("T2",), note="keep the label")),
        ("the problems with the label", Wanted(task="the problems with the label")),
        ("I18n is broken", Wanted(task="I18n is broken")),
        ("I think it is slow", Wanted(task="I think it is slow")),
    ],
)
def test_what_is_wanted(args: str, wanted: Wanted) -> None:
    assert parse(args) == wanted


async def ask(app: App, command: str, args: str = "", *, author: str = "alice") -> str | None:
    """Returns the answer, if there is one."""
    forge = app.plugins.forge
    comment = CommentRef(pr=REF, id="77")
    before = len(forge.comments)  # type: ignore[attr-defined]
    await app.deliver(
        CommandIssued(
            delivery_id="d", pr=REF, author=author, command=command, args=args, comment=comment
        )
    )
    said = [b for _, b in forge.comments[before:] if b.startswith("> ")]  # type: ignore[attr-defined]
    assert len(said) <= 1
    return said[0] if said else None


@pytest.fixture
async def tried(landing: App, agent: WorkingAgent, forge: LocalForge) -> App:
    """A clean review, and an app that was tried out."""
    reviewing(agent, [])
    commit(forge, "main", config=CONFIG + ROUTES)
    commit(forge, "feature", config=CONFIG + ROUTES)
    agent.responses["explore"] = TRIED
    agent.commands |= {"Order twice": "echo '# once' >> app.py"}
    agent.commands |= {"Bigger button": "echo '# big' >> app.py", "typos": "echo '# t' >> app.py"}
    await landing.configure(explore=True)
    await landing.opened()
    return landing


async def test_seen_and_answered(app: App, forge: LocalForge) -> None:
    await app.configure()
    await app.opened()
    said = await ask(app, "fix", "F1 use math.add")
    assert [c.id for c in forge.acknowledged] == ["77"]
    assert said and said.startswith("> /reviewer fix F1 use math.add\n\n@alice I pushed 1 commit.")
    assert re.search(r"- \*\*Subtracts\*\*: fixed in \w+\. Done\.", said)
    said = await ask(app, "fix")
    assert said and "**Undocumented**: fixed in" in said and "**Subtracts**" not in said
    assert "**Doubtful**: nothing changed. Do you want A or B?" in said
    assert "**Unsure**: I couldn't do this" in said
    said = await ask(app, "fix", "F1")
    assert said and "done already" in said and len(forge.pushes) == 2


async def test_strangers_get_nothing(app: App, forge: LocalForge) -> None:
    await app.configure()
    assert await ask(app, "fix", author="eve") is None
    assert forge.acknowledged == [] and forge.comments == []


async def test_unknown_commands(app: App) -> None:
    await app.configure()
    said = await ask(app, "fixx")
    assert said and "/reviewer try" in said


async def test_fixing_what_trying_it_out_showed(tried: App, forge, agent) -> None:
    said = await ask(tried, "fix", "T1 I1")
    assert said and "I pushed 2 commits" in said
    prompts = [t.prompt for t in agent.tasks if t.kind.value == "fix"]
    assert "alice asks you to solve this problem" in prompts[0] and "Page: /x" in prompts[1]
    assert await tried.statuses() == {}  # they are no findings
    assert (await tried.findings.check_status(REF)).title == "No problems"
    own = [t.prompt for t in agent.tasks if "automated fixer" in t.prompt][0]
    assert "- Order twice\n" in own and "- Bigger button\n" in own
    html = bytes((await report_page(tried.sessions, tried.plugins).page(REF)).body).decode()
    assert 'value="T2"' in html and 'value="T1"' not in html and html.count("Fixed in ") >= 2
    said = await ask(tried, "fix", "problems")  # what is left, which this agent can't do
    assert said and "couldn't fix it" in said
    said = await ask(tried, "fix", "T9")
    assert said and "There is no T9" in said


async def test_anything_else(tried: App, forge, agent) -> None:
    said = await ask(tried, "fix", "the typos in the footer")
    assert said and "**the typos in the footer**: fixed in" in said
    [prompt] = [t.prompt for t in agent.tasks if t.kind.value == "fix"]
    assert "<request>\nthe typos in the footer" in prompt


async def test_nothing_before_a_review(app: App) -> None:
    await app.configure()
    said = await ask(app, "fix", "the typos")
    assert said and "review this pull request first" in said


async def test_trying_again(tried: App, agent, forge) -> None:
    await ask(tried, "fix", "T1")
    await tried.configure(explore=False)  # by hand it works all the same
    reviews = len(forge.reviews)
    said = await ask(tried, "try", "on a phone")
    assert said and "- T2: Go back" in said and "- I1: Bigger button" in said
    assert "`/reviewer fix T1`" in said and len(forge.reviews) == reviews
    prompt = [t.prompt for t in agent.tasks if t.kind.value == "explore"][-1]
    assert "- Order twice (should be solved now)" in prompt and "on a phone" in prompt
    del agent.responses["explore"]
    said = await ask(tried, "try")
    assert said and "failed" in said


# --- On the report -------------------------------------------------------------------------


@pytest.fixture
def client(tmp_path, plugins, forge):
    forge.sign_in_label = "Fake"
    forge.permissions = {(REPO, "ann"): Permission.READ, (REPO, "bob"): Permission.WRITE}
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_path=tmp_path / "web.db",
        start_worker=False,
        public_url="https://reviewer.example",
        encryption_key="k",
        setup_token="t",
    )
    base = "https://reviewer.example"
    app = create_app(settings, plugins=plugins)
    with TestClient(app, base_url=base, follow_redirects=False) as c:
        yield c


@pytest.fixture
def report(client, forge) -> str:
    state, call = client.app.state, client.portal.call
    reports, pr = Reports(state.sessions), forge.pull_requests[REF]
    store = state.review_settings
    call(store.save, store.scope(REPO), ReviewSettings(enabled=True))
    call(reports.put, pr, EXPLORATION, Exploration.model_validate(TRIED).model_dump())
    return call(reports.link, REF, "https://reviewer.example")


def sign_in(client, report: str, user: str) -> str:
    state = client.get(f"{report}/sign-in").headers["location"].split("state=")[1].split("&")[0]
    client.get("/auth/callback", params={"code": user, "state": state})
    return client.get(report).text


def test_buttons_are_for_those_who_can_push(client, report) -> None:
    form = {"do": "try", "note": "the  footer"}
    assert client.post(f"{report}/ask", data=form).status_code == 403
    html = sign_in(client, report, "ann")
    assert "Try it out again" not in html and "Have the reviewer fix" not in html
    assert client.post(f"{report}/ask", data=form).status_code == 403
    html = sign_in(client, report, "bob")
    assert "Try it out again" in html and "Have the reviewer fix" in html
    elsewhere = {"origin": "https://evil.example"}
    assert client.post(f"{report}/ask", data=form, headers=elsewhere).status_code == 403
    assert client.post(f"{report}/ask", data=form).headers["location"].endswith("#tried")
    sections = client.portal.call(Reports(client.app.state.sessions).sections, REF)
    assert sections[EXPLORATION].state == WORKING
    html = client.get(report).text
    assert "bob asked on this page: <code>/reviewer try the footer</code>" in html


def test_asking_without_leaving_the_page(client, report, forge) -> None:
    client.post("/login", data={"token": "t"})

    def press(**form) -> dict:
        answer = client.post(f"{report}/ask", data=form, headers={"HX-Request": "true"})
        assert answer.status_code == 204
        return json.loads(answer.headers["hx-trigger"])["toast"]

    said = press(do="fix", items="T1 I1")
    assert said["bad"] and "review this pull request first" in said["text"]
    assert press(do="fix", items="T9")["text"].startswith("There is no T9")
    assert client.post(f"{report}/ask", data={"do": "fix", "items": "T1"}).status_code == 409
    row = ReviewRow(
        **{"forge": REPO.forge, "repo": REPO.full_name, "number": REF.number, "head_sha": "a"},
        **{"summary": "", "input_tokens": 0, "output_tokens": 0},
    )

    async def reviewed() -> None:
        async with client.app.state.sessions.begin() as session:
            session.add(row)

    client.portal.call(reviewed)
    said = press(do="fix", items="T1 I1")
    assert not said["bad"] and "fixing T1, I1" in said["text"]
    html = client.get(report).text
    assert html.count("Being fixed") == 2 and "data-working" in html
    assert 'value="T2"' in html and 'value="T1"' not in html
    assert forge.comments == []  # it was said here


def test_scripts_are_our_own(client, report) -> None:
    client.post("/login", data={"token": "t"})
    sources = re.findall(r'<script src="([^"]+)"', client.get(report).text)
    assert len(sources) == 3
    for source in sources:
        assert source.startswith("/static/") and client.get(source).status_code == 200


def test_address_for_coding_agents(client, report, forge, monkeypatch) -> None:
    html = sign_in(client, report, "ann")
    [address] = re.findall(r'data-agent="([^"]+)"', html)
    client.cookies.clear()
    text = client.get(address).text
    assert "### T1: Order twice" in text and "### I1: Bigger button" in text
    assert "Open it" not in text
    only = client.get(address, params={"items": "T2"}).text
    assert "Go back" in only and "Order twice" not in only
    # It opens nothing else, and stops when the person loses access or time passes.
    sealed = address.rpartition("/")[2].removesuffix(".md")
    assert client.get(report, headers={"Cookie": f"reader={sealed}"}).status_code == 401
    assert client.get(address.replace(sealed, f"x{sealed}")).status_code == 403
    other = client.portal.call(
        Reports(client.app.state.sessions).link,
        REF.model_copy(update={"number": 2}),
        "https://reviewer.example",
    )
    assert client.get(f"{other}/agent/{sealed}.md").status_code == 403
    forge.permissions[(REPO, "ann")] = Permission.NONE
    monkeypatch.setattr("reviewbyrobot.web.readers.PERMISSION_CACHE_S", 0)
    assert client.get(address).status_code == 403


def test_details_of_findings_are_for_agents_too() -> None:
    from reviewbyrobot.db.models import FindingRow
    from reviewbyrobot.items import items
    from reviewbyrobot.web.agent import as_markdown

    row = FindingRow(id="1", status="open", **FINDING)
    text = as_markdown(REF, {}, items([row], None, []), [], "https://x")
    assert "### F1: " in text and f"`{FINDING['file']}:{FINDING['line']}`" in text
