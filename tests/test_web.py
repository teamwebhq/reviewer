from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from reviewbyrobot.app import create_app
from reviewbyrobot.config import Settings
from reviewbyrobot.db import make_engine, make_sessionmaker
from reviewbyrobot.db.models import FindingRow, ReviewRow, utcnow
from reviewbyrobot.domain import RepoInfo, RepoRef
from reviewbyrobot.environment import Environments
from reviewbyrobot.plugins.fakes import (
    FakeAgent,
    FakeForge,
    FakeSandboxProvider,
    MemoryArtifactStore,
)
from reviewbyrobot.plugins.interfaces import PluginError
from reviewbyrobot.plugins.loader import Plugins

URL = "/repos/acme/app"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        database_path=tmp_path / "app.db",
        start_worker=False,
        setup_token="open-sesame",
        encryption_key="a real key",
    )


@pytest.fixture
def forge() -> FakeForge:
    forge = FakeForge()
    forge.repos = [
        RepoInfo(ref=RepoRef(forge="fake", owner="acme", name=n)) for n in ("app", "site")
    ]
    return forge


@pytest.fixture
def plugins(forge: FakeForge, tmp_path: Path) -> Plugins:
    return Plugins(
        forge=forge,
        sandbox=FakeSandboxProvider({"root": str(tmp_path / "sb")}),
        agent=FakeAgent(),
        store=MemoryArtifactStore(),
    )


@pytest.fixture
def client(settings: Settings, plugins: Plugins):
    with TestClient(create_app(settings, plugins=plugins)) as c:
        c.get("/login?token=open-sesame")
        yield c


async def test_state_of_the_app(client: TestClient, settings: Settings, plugins: Plugins) -> None:
    assert "Nothing has been set up yet" in client.get(URL).text
    engine = make_engine(settings.database_path)
    environments = Environments(make_sessionmaker(engine), plugins)
    repo = RepoRef(forge="fake", owner="acme", name="app")
    await environments._update(repo, failed_key="k", failed_at=utcnow(), error="no <database>")
    page = client.get(URL).text
    assert "failed just now" in page and "no &lt;database&gt;" in page
    snapshot = {"provider": "fake", "id": "1", "name": "n"}
    await environments._update(
        repo,
        snapshot=snapshot,
        snapshot_key="k",
        commit="abcdef123456",
        built_at=utcnow(),
        build_seconds=90,
        error=None,
    )
    page = client.get(URL).text
    assert "abcdef12" in page and "90 seconds" in page
    client.post(URL, data={"build_again": "1"})
    assert "will be set up again" in client.get(URL).text
    assert (await environments.row(repo)).snapshot == snapshot
    await engine.dispose()


def test_variables_are_saved_but_not_shown(client: TestClient) -> None:
    text = "KEY=hunter22hunter22\nPORT=3306"
    client.post(URL, data={"add_variables": "1", "variables": text})
    page = client.get(URL).text
    assert "<code>KEY</code>" in page and "<code>PORT</code>" in page and "hunter22" not in page
    client.post(URL, data={"remove_variable": "KEY"})
    page = client.get(URL).text
    assert "<code>KEY</code>" not in page and "<code>PORT</code>" in page
    wrong = client.post(URL, data={"add_variables": "1", "variables": "hunter22hunter22"})
    assert wrong.status_code == 400
    assert "Line 1" in wrong.text and "hunter22" not in wrong.text


async def test_screenshots_need_no_sign_in(client: TestClient, plugins: Plugins) -> None:
    await plugins.store.put(f"screenshots/{'a' * 32}.png", b"png", "image/png")
    client.cookies.clear()
    shown = client.get(f"/screenshots/{'a' * 32}.png")
    assert shown.content == b"png" and shown.headers["content-type"] == "image/png"
    for other in ("b" * 32, "..%2Fapp"):
        assert client.get(f"/screenshots/{other}.png").status_code == 404


def switch(client: TestClient, name: str) -> str:
    return (
        client.get("/").text.split(f'aria-label="Review {name}"')[0].rsplit("aria-checked=", 1)[1]
    )


@pytest.mark.parametrize("path", ["/", "/defaults", "/skills", "/skills/new", URL, "/setup"])
def test_needs_a_sign_in(settings: Settings, plugins: Plugins, path: str) -> None:
    with TestClient(create_app(settings, plugins=plugins)) as client:
        for cookie in (None, "x", "9999999999.bad", "é.é"):
            headers = {"Cookie": f"session={cookie}".encode()} if cookie else {}
            response = client.get(path, headers=headers)
            assert response.status_code == 401
            assert "Setup token" in response.text and "acme" not in response.text
        assert client.post(URL, data={"switch": "on"}).status_code == 401
        assert client.post("/login", data={"token": "wrong"}).status_code == 401
        assert client.post("/login", data={"token": "open-sesame"}).status_code == 200


def test_switch_on_its_own_page(client: TestClient) -> None:
    for state, checked in (("on", "true"), ("off", "false")):
        response = client.post(URL, data={"switch": state, "stay": "1"}, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"] == URL
        assert f'aria-checked="{checked}"' in client.get(URL).text


def test_asks_for_a_reviewer_yml(client: TestClient) -> None:
    assert "Write the file for me" in client.get(URL).text
    client.post(URL, data={"init": "1", "stay": "1"})
    page = client.get(URL).text
    assert "Waiting for its turn" in page and 'name="stop_init"' in page
    client.post(URL, data={"stop_init": "1", "stay": "1"})
    page = client.get(URL).text
    assert "Stopping" in page and 'name="stop_init"' not in page


def test_a_session_outlives_a_restart_but_not_a_new_token(
    client: TestClient, settings: Settings, plugins: Plugins
) -> None:
    for token, status in (("open-sesame", 200), ("changed", 401)):
        again = settings.model_copy(update={"setup_token": token})
        with TestClient(create_app(again, plugins=plugins), cookies=client.cookies) as restarted:
            assert restarted.get("/").status_code == status


def test_guessing_the_token_is_slow(
    settings: Settings, plugins: Plugins, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("reviewbyrobot.web.auth.MAX_WRONG", 3)
    with TestClient(create_app(settings, plugins=plugins)) as client:
        for _ in range(3):
            assert client.get("/login?token=guess").status_code == 401
        for attempt in (client.get("/login?token=open-sesame"), client.get("/setup?token=x")):
            assert attempt.status_code == 429 and "Try again in a minute" in attempt.text
        assert client.post("/login", data={"token": "open-sesame"}).status_code == 429
        assert client.get("/").status_code == 401
        monkeypatch.setattr("reviewbyrobot.web.auth.WRONG_WINDOW_S", 0)  # a minute later
        assert client.get("/login?token=open-sesame").status_code == 200


def test_cookies_are_for_https_only_behind_a_proxy(settings: Settings, plugins: Plugins) -> None:
    with TestClient(create_app(settings, plugins=plugins), follow_redirects=False) as client:
        plain = client.get("/login?token=open-sesame")
        assert "Secure" not in plain.headers["set-cookie"]
        proxied = client.get("/login?token=open-sesame", headers={"X-Forwarded-Proto": "https"})
        assert "Secure" in proxied.headers["set-cookie"]


def test_the_access_log_has_no_secrets() -> None:
    import logging

    from reviewbyrobot.__main__ import HideSecrets

    def logged(address: str) -> str:
        args = ("127.0.0.1:1", "GET", address, "1.1", 303)
        record = logging.LogRecord(
            "uvicorn.access", logging.INFO, "", 0, "%s %s %s %s %d", args, None
        )
        assert HideSecrets().filter(record)
        return record.getMessage()

    assert "open-sesame" not in logged("/login?token=open-sesame")
    assert "open-sesame" not in logged("/setup?x=1&token=open-sesame")
    assert "s3" not in logged("/setup/forge/github-app/callback?code=s3cret&state=s3")
    assert "/report/abc/agent/[hidden].md?items=F1" in logged(
        "/report/abc/agent/YQ.1.ff.md?items=F1"
    )
    assert logged("/repos/acme/app?saved").endswith("GET /repos/acme/app?saved 1.1 303")


def test_sign_out(client: TestClient) -> None:
    client.post("/logout")
    assert client.get("/").status_code == 401


def test_forms_from_other_sites_are_refused(client: TestClient) -> None:
    data = {"switch": "on"}
    evil = client.post(URL, data=data, headers={"Origin": "https://evil.test"})
    assert evil.status_code == 403
    own = client.post(URL, data=data, headers={"Origin": "http://testserver"})
    assert own.status_code == 200


def test_repositories_are_off_until_switched_on(client: TestClient) -> None:
    assert switch(client, "acme/app").startswith('"false"')
    client.post(URL, data={"switch": "on"})
    assert switch(client, "acme/app").startswith('"true"')
    assert switch(client, "acme/site").startswith('"false"')
    found = client.get("/?q=SITE").text
    assert "acme/site" in found and "acme/app" not in found
    assert client.post("/repos/acme/unknown", data={"switch": "on"}).status_code == 404


def test_a_forge_problem_is_shown(
    client: TestClient, forge: FakeForge, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail() -> list[RepoInfo]:
        raise PluginError("not set up yet")

    monkeypatch.setattr(forge, "list_repos", fail)
    response = client.get("/?refresh")
    assert response.status_code == 200 and "not set up yet" in response.text
    assert client.get("/repos/acme/other").status_code == 502


def test_repository_settings(client: TestClient) -> None:
    client.post("/skills", data={"name": "views", "description": "For views", "content": "Look."})
    form = {
        "enabled": "on",
        "pickiness": "serious",
        "own_kinds": "1",
        "kinds": ["bug", "docs"],
        "instructions": "Mind the <gap>.",
        "skill:views": "on",
    }
    saved = client.post(URL, data=form)
    assert saved.status_code == 200 and "Saved." in saved.text
    assert "Mind the &lt;gap&gt;." in saved.text
    assert "Only serious problems · bugs, docs · 1 skill · own settings" in client.get("/").text
    # The switch in the list leaves the rest alone.
    client.post(URL, data={"switch": "off"})
    assert "Mind the" in client.get(URL).text

    refused = client.post(URL, data={"own_kinds": "1", "enabled": "on"})
    assert refused.status_code == 400 and "at least one" in refused.text
    assert client.post(URL, data={"pickiness": "extremely"}).status_code == 400
    assert "Mind the" in client.get(URL).text


def test_defaults_apply_to_repositories(client: TestClient) -> None:
    form = {"pickiness": "everything", "kinds": "tests", "instructions": "Always."}
    assert client.post("/defaults", data=form).status_code == 200
    page = client.get(URL).text
    assert "Now: Everything" in page and "Now: Tests" in page and "Always." in page


def test_skills(client: TestClient) -> None:
    form = {"name": "views", "description": "For views", "content": "Look.", "on_by_default": "1"}
    assert "On by default" in client.post("/skills", data=form).text
    assert "already a skill" in client.post("/skills", data=form).text
    edited = client.post("/skills/views", data={"description": "Other", "content": "Look twice."})
    assert "Off by default" in edited.text
    assert "Look twice." in client.get("/skills/views").text
    client.post(URL, data={"skill:views": "on"})
    client.post("/skills/views/delete")
    assert client.get("/skills/views").status_code == 404
    client.post("/skills", data={**form, "on_by_default": ""})
    assert '<option value="on" selected>' not in client.get(URL).text


async def _dismissed(client: TestClient, repo: str) -> None:
    async with client.app.state.sessions.begin() as session:  # type: ignore[attr-defined]
        values = {"file": "a", "line": 1, "severity": 1, "confidence": 1, "category": "bug"}
        finding = FindingRow(id=repo, title="Uses floats", body="b", status="dismissed", **values)
        finding.dismissed_because = "prices are rounded later"
        review = ReviewRow(forge="fake", repo=repo, number=4, head_sha="x", summary="s")
        review.input_tokens = review.output_tokens = 0
        review.findings = [finding]
        session.add(review)


def test_lessons_can_be_forgotten(client: TestClient) -> None:
    lesson = "prices are rounded later"
    for repo in ("acme/app", "acme/site"):
        client.portal.call(_dismissed, client, repo)  # type: ignore[union-attr]
    assert lesson in client.get(URL).text and "#4" in client.get(URL).text
    client.post(URL, data={"forget": "acme/site"})  # another repository's
    assert lesson in client.get("/repos/acme/site").text
    assert lesson not in client.post(URL, data={"forget": "acme/app"}).text


def test_pushing_settings(client: TestClient) -> None:
    form = {"kinds": "bug", "autofix": "serious", "resolve_conflicts": "on"}
    client.post("/defaults", data=form)
    page = client.get(URL).text
    assert "Now: Serious problems it is sure about" in page and "Now: On" in page
    assert "At least 85% confidence and a severity of 60" in page
    assert "It always reviews what it pushed" in page and "After 3 rounds" in page
    page = client.post(URL, data={"autofix": "off", "resolve_conflicts": "off"}).text
    assert 'name="resolve_conflicts" value="off" checked' in page
    assert 'name="autofix" value="off" checked' in page


def make_zip(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


SKILL = "---\nname: views\ndescription: For views\n---\nSee rules.md"


def upload(client: TestClient, data: bytes, name: str = "skills.zip"):
    return client.post("/skills/upload", files={"file": (name, data)})


async def _skills(client: TestClient) -> dict:
    policy = await client.app.state.review_settings.policy(  # type: ignore[attr-defined]
        RepoRef(forge="fake", owner="acme", name="app")
    )
    return {s.name: s for s in policy.skills}


def test_upload_skills(client: TestClient) -> None:
    files = {
        "pack/views/SKILL.md": SKILL,
        "pack/views/rules.md": "One.",
        "pack/views/examples/SKILL.md": "not a skill of its own",
        "pack/API Rules/SKILL.md": "---\ndescription: For APIs\n---\nBe careful.",
        "__MACOSX/pack/views/._SKILL.md": "junk",
        "README.md": "about the pack",
    }
    page = upload(client, make_zip(files)).text
    assert "Uploaded api-rules, views." in page and "3 files" in page
    skills = client.portal.call(_skills, client)  # type: ignore[union-attr]
    assert skills["views"].files == {
        "rules.md": b"One.",
        "examples/SKILL.md": b"not a skill of its own",
    }
    assert skills["api-rules"].content == "Be careful."
    assert "rules.md" in client.get("/skills/views").text

    # Editing keeps the other files, uploading replaces them, and neither switches it on again.
    client.post("/skills/views", data={"description": "Other", "content": "New."})
    skills = client.post(URL, data={"skill:views": "on"}) and client.portal.call(_skills, client)  # type: ignore[union-attr]
    assert len(skills["views"].files) == 2
    page = upload(client, make_zip({"SKILL.md": SKILL, "rules.md": "Two."})).text
    assert "Off by default" in page
    skills = client.portal.call(_skills, client)  # type: ignore[union-attr]
    assert skills["views"].files == {"rules.md": b"Two."}
    client.post("/skills/views/delete")
    assert "Uploaded solo." in upload(client, b"---\ndescription: d\n---\nx", "Solo.md").text


@pytest.mark.parametrize(
    ("name", "data", "says"),
    [
        ("a.zip", make_zip({"notes.txt": "x"}), "no SKILL.md"),
        ("a.zip", make_zip({"SKILL.md": SKILL, "../evil": "x"}), "bad path"),
        ("a.zip", make_zip({"SKILL.md": SKILL, "/etc/x": "x"}), "bad path"),
        ("a.zip", make_zip({"a/SKILL.md": SKILL, "b/SKILL.md": SKILL}), "same name"),
        ("a.zip", make_zip({"views/SKILL.md": "no description"}), "views/SKILL.md: Describe"),
        ("a.zip", make_zip({"SKILL.md": SKILL, "big": "0" * (21 << 20)}), "too large"),
        ("a.zip", make_zip({"SKILL.md": SKILL})[:-30], "Upload a zip"),
        ("a.exe", b"MZ", "Upload a zip"),
        ("a.zip", b"", "Choose a file"),
    ],
)
def test_bad_uploads(client: TestClient, name: str, data: bytes, says: str) -> None:
    response = upload(client, data, name)
    assert response.status_code == 400 and says in response.text
    assert client.portal.call(_skills, client) == {}  # type: ignore[union-attr]
