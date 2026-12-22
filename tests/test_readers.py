from __future__ import annotations

import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from reviewbyrobot.app import create_app
from reviewbyrobot.config import Settings
from reviewbyrobot.domain import Permission
from reviewbyrobot.plugins.interfaces import PluginError
from reviewbyrobot.reports import Reports
from tests.conftest import REF, REPO

BASE = "https://reviewer.example"


@pytest.fixture
def client(tmp_path, plugins, forge):
    forge.sign_in_label = "Fake"
    forge.permissions = {(REPO, "ann"): Permission.READ, (REPO, "eve"): Permission.NONE}
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_path=tmp_path / "test.db",
        start_worker=False,
        public_url=BASE,
        encryption_key="k",
        setup_token="t",
    )
    with TestClient(
        create_app(settings, plugins=plugins), base_url=BASE, follow_redirects=False
    ) as c:
        yield c


@pytest.fixture
def report(client: TestClient) -> str:
    link = client.portal.call(Reports(client.app.state.sessions).link, REF, BASE)  # type: ignore
    return link.removeprefix(BASE)


def sign_in(client: TestClient, report: str, user: str):
    left = client.get(f"{report}/sign-in")
    asked = parse_qs(urlsplit(left.headers["location"]).query)
    assert asked["back"] == [f"{BASE}/auth/callback"]
    verifier = client.cookies["reader_sign_in"].split(".")[1]
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    assert asked["challenge"] == [digest.decode().rstrip("=")]
    return client.get("/auth/callback", params={"code": user, "state": asked["state"][0]})


def test_people_who_can_read_the_repository_can_read_the_report(client, report) -> None:
    refused = client.get(report)
    assert refused.status_code == 401
    assert "Continue with Fake" in refused.text and REPO.full_name not in refused.text
    back = sign_in(client, report, "ann")
    assert back.headers["location"] == report
    assert "HttpOnly" in back.headers["set-cookie"] and "Secure" in back.headers["set-cookie"]
    shown = client.get(report)
    assert shown.status_code == 200 and "no-store" in shown.headers["cache-control"]
    # This is no session for the settings.
    assert client.get("/").status_code == 401
    client.cookies.set("session", client.cookies["reader"])
    assert client.get("/").status_code == 401


def test_others_cannot(client, report) -> None:
    sign_in(client, report, "eve")
    refused = client.get(report)
    assert refused.status_code == 403
    assert "eve" in refused.text and "sign-in?switch" in refused.text
    assert client.get(f"{report}/sign-in?switch").headers["location"].endswith("&choose")


def test_access_that_was_just_given_counts_at_once(client, report, forge) -> None:
    sign_in(client, report, "eve")
    assert client.get(report).status_code == 403
    forge.permissions[(REPO, "eve")] = Permission.READ
    assert client.get(report).status_code == 200


def test_unknown_access_is_no_access(client, report, forge, monkeypatch) -> None:
    async def down(*_args):
        raise PluginError("it is down")

    monkeypatch.setattr(forge, "permission", down)
    sign_in(client, report, "ann")
    shown = client.get(report)
    assert shown.status_code == 502 and "it is down" in shown.text


@pytest.mark.parametrize("cookie", ["", "x", "..", "YW5u.9999999999.bad", "YW5u.x.", "é.é.é"])
def test_forged_cookies(client, report, cookie: str) -> None:
    assert client.get(report, headers={"Cookie": f"reader={cookie}".encode()}).status_code == 401


def test_cookie_of_someone_else_or_from_the_past(client, report, monkeypatch) -> None:
    sign_in(client, report, "eve")
    _, expires, signature = client.cookies["reader"].split(".")
    client.cookies.clear()
    changed = f"reader=YW5u.{expires}.{signature}"
    assert client.get(report, headers={"Cookie": changed}).status_code == 401
    monkeypatch.setattr("reviewbyrobot.web.readers.SESSION_S", -1)
    sign_in(client, report, "ann")
    past = client.cookies.get("reader")
    assert past is None or client.get(report).status_code == 401


def test_sign_in_must_start_in_the_same_browser(client, report) -> None:
    left = client.get(f"{report}/sign-in")
    [state] = parse_qs(urlsplit(left.headers["location"]).query)["state"]
    for params in ({"state": "other", "code": "ann"}, {"code": "ann"}):
        assert client.get("/auth/callback", params=params).status_code == 400
    assert client.get("/auth/callback", params={"state": state}).status_code == 400  # said no
    assert client.get("/auth/callback", params={"state": state, "code": ""}).status_code == 502
    client.cookies.clear()
    wrong = client.get("/auth/callback", params={"state": state, "code": "ann"})
    assert wrong.status_code == 400 and "reader" not in client.cookies
    assert client.get("/auth/callback", params={"state": "", "code": "ann"}).status_code == 400


def test_the_way_back_stays_on_this_site(client, report) -> None:
    left = client.get(f"{report}/sign-in")
    [state] = parse_qs(urlsplit(left.headers["location"]).query)["state"]
    verifier = client.cookies["reader_sign_in"].split(".")[1]
    client.cookies.set("reader_sign_in", f"{state}.{verifier}./evil.test/x")
    back = client.get("/auth/callback", params={"code": "ann", "state": state})
    assert back.status_code == 303 and back.headers["location"] == "/"


def test_setup_token_opens_reports_too(client, report) -> None:
    client.post("/login", data={"token": "t"})
    assert client.get(report).status_code == 200


def test_without_a_sign_in_the_address_is_enough(client, report, forge) -> None:
    forge.sign_in_label = ""
    assert client.get(report).status_code == 200
    assert client.get(f"{report}/sign-in").status_code == 404
    assert client.get("/auth/callback").status_code == 404
