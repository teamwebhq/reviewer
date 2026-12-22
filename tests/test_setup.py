from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from reviewbyrobot.app import create_app
from reviewbyrobot.config import Settings
from reviewbyrobot.domain import SetupField, SetupRedirect, SetupResult, SetupStep
from reviewbyrobot.plugins.fakes import FakeForge
from reviewbyrobot.plugins.loader import Plugins, load_all

STEP = "/setup/forge/webhook"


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
def client(settings: Settings):
    with TestClient(create_app(settings), base_url="http://localhost:8000") as c:
        yield c


def test_needs_the_token(client: TestClient) -> None:
    assert client.get("/setup").status_code == 401
    assert client.get("/setup?token=wrong").status_code == 401
    assert client.post(STEP, data={"webhook_secret": "x"}).status_code == 401
    response = client.get("/setup?token=open-sesame")
    assert response.status_code == 200
    assert "token" not in str(response.url)
    assert "Webhook secret" in response.text


def test_saves_encrypted_applies_now_and_after_a_restart(
    client: TestClient, settings: Settings
) -> None:
    client.get("/setup?token=open-sesame")
    response = client.post(STEP, data={"webhook_secret": "tell-no-one"})
    assert response.status_code == 200
    assert 'class="ok">Saved' in response.text
    assert "tell-no-one" not in response.text
    assert client.app.state.plugins.forge.webhook_secret == b"tell-no-one"  # type: ignore[attr-defined]

    client.post(STEP, data={"webhook_secret": ""})  # empty keeps what was saved
    with create_engine(f"sqlite:///{settings.database_path}").connect() as db:
        [stored] = db.execute(text("select value_encrypted from plugin_settings")).scalars()
    assert b"tell-no-one" not in stored
    with TestClient(create_app(settings)) as restarted:
        assert restarted.app.state.plugins.forge.webhook_secret == b"tell-no-one"  # type: ignore[attr-defined]


def test_says_what_is_done(client: TestClient) -> None:
    assert client.get("/setup/status").status_code == 401
    client.get("/setup?token=open-sesame")
    assert client.get("/setup/status").json()["forge"] == {"webhook": False}
    client.post(STEP, data={"webhook_secret": "tell-no-one"})
    status = client.get("/setup/status")
    assert status.json()["forge"] == {"webhook": True}
    assert "tell-no-one" not in status.text


def test_refuses_to_store_secrets_under_the_default_key(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        database_path=tmp_path / "app.db",
        start_worker=False,
        setup_token="open-sesame",
    )
    with TestClient(create_app(settings)) as client:
        client.get("/setup?token=open-sesame")
        response = client.post(STEP, data={"webhook_secret": "x"})
        assert response.status_code == 400
        assert "ENCRYPTION_KEY" in response.text


class OptionalFieldForge(FakeForge):
    def setup_steps(self) -> list[SetupStep]:
        model = SetupField(name="model", label="Model", secret=False, required=False)
        key = SetupField(name="webhook_secret", label="Key")
        return [SetupStep(id="webhook", title="Options", fields=[key, model])]


async def test_shows_what_is_saved(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    async def load(kind: str, name: str, options: dict[str, str]) -> FakeForge:
        return OptionalFieldForge(options)

    monkeypatch.setattr("reviewbyrobot.web.setup.load", load)
    kinds = {"forge": "fake", "sandbox": "fake", "agent": "fake", "store": "memory"}
    plugins = await load_all(kinds, {})
    plugins.forge = OptionalFieldForge()
    with TestClient(create_app(settings, plugins=plugins)) as client:
        assert "Change" not in client.get("/setup?token=open-sesame").text
        page = client.post(STEP, data={"webhook_secret": "hush", "model": "opus<"}).text
        assert "hush" not in page and "opus&lt;" in page and page.count(">Change<") == 2
        # One field at a time leaves the other alone.
        assert "sonnet" in client.post(STEP, data={"model": "sonnet"}).text
        assert plugins.forge.webhook_secret == b"hush"  # type: ignore[attr-defined]
        page = client.post(STEP, data={"remove": "model"}).text
        assert "sonnet" not in page and "Not set" in page
        assert client.post(STEP, data={"remove": "webhook_secret"}).status_code == 400
        monkeypatch.setenv("PLUGIN_FORGE_WEBHOOK_SECRET", "from-env")
        page = client.get("/setup").text
        assert "PLUGIN_FORGE_WEBHOOK_SECRET" in page and "from-env" not in page


class RedirectingForge(FakeForge):
    def setup_steps(self) -> list[SetupStep]:
        name = SetupField(name="name", label="Name", secret=False, suggestions=["K7", "X<4"])
        return [SetupStep(id="webhook", title="Connect", redirect_flow=True, fields=[name])]

    def setup_redirect(
        self,
        step_id: str,
        values: Mapping[str, str],
        *,
        base_url: str,
        callback_url: str,
        state: str,
    ) -> SetupRedirect:
        return SetupRedirect(
            url="https://forge.test/new", fields={"s": state, "back": callback_url}
        )

    async def finish_setup(self, step_id: str, params: Mapping[str, str]) -> SetupResult:
        return SetupResult(
            options={"webhook_secret": params["code"]},
            message="<b>hi</b>",
            logo_url="https://forge.test/logo",
        )


async def test_redirect_flow_checks_state(settings: Settings) -> None:
    kinds = {"forge": "fake", "sandbox": "fake", "agent": "fake", "store": "memory"}
    plugins: Plugins = await load_all(kinds, {})
    plugins.forge = RedirectingForge()
    app = create_app(settings, plugins=plugins)
    with TestClient(app, base_url="http://localhost:8000") as client:
        page = client.get("/setup?token=open-sesame").text
        assert 'value="K7"' in page and "X<4" not in page
        form = client.post(STEP).text
        assert 'action="https://forge.test/new"' in form
        assert "http://localhost:8000/setup/forge/webhook/callback" in form
        state = form.split('name="s" value="')[1].split('"')[0]

        forged = client.get(f"{STEP}/callback?code=evil&state=guess")
        assert forged.status_code == 400
        done = client.get(f"{STEP}/callback?code=granted&state={state}")
        assert done.status_code == 200
        assert "&lt;b&gt;hi" in done.text
        assert "https://forge.test/logo" in done.text and "/static/robots/dome.png" in done.text
        assert client.get("/static/robots/dome.png").headers["content-type"] == "image/png"
        assert plugins.forge.webhook_secret == b"granted"  # type: ignore[attr-defined]
        again = client.get(f"{STEP}/callback?code=granted&state={state}")
        assert again.status_code == 400
