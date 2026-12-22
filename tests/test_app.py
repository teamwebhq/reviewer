from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from reviewbyrobot.app import create_app
from reviewbyrobot.config import Settings
from reviewbyrobot.plugins.fakes import (
    FakeAgent,
    FakeForge,
    FakeSandboxProvider,
    MemoryArtifactStore,
)
from reviewbyrobot.plugins.loader import Plugins

EVENT = {
    "type": "pull_request_changed",
    "delivery_id": "d-1",
    "pr": {"repo": {"forge": "fake", "owner": "acme", "name": "app"}, "number": 7},
    "action": "opened",
    "actor": "alice",
    "head_sha": "abc123",
}


@pytest.fixture
def forge() -> FakeForge:
    return FakeForge()


@pytest.fixture
def client(tmp_path: Path, forge: FakeForge):
    settings = Settings(_env_file=None, database_path=tmp_path / "app.db", start_worker=False)
    plugins = Plugins(
        forge=forge,
        sandbox=FakeSandboxProvider({"root": str(tmp_path / "sb")}),
        agent=FakeAgent(),
        store=MemoryArtifactStore(),
    )
    with TestClient(create_app(settings, plugins=plugins)) as c:
        yield c


def post_event(client: TestClient, forge: FakeForge, events: list[dict], *, sign: bool = True):
    body = json.dumps(events).encode()
    headers = {"X-Fake-Signature": forge.sign(body)} if sign else {}
    return client.post("/webhooks/fake", content=body, headers=headers)


def test_healthz(client: TestClient) -> None:
    body = client.get("/healthz").json()
    assert body["status"] == "ok"
    assert body["busy"] == 0
    assert body["plugins"] == {
        "forge": "fake",
        "sandbox": "fake",
        "agent": "fake",
        "store": "memory",
    }


def test_webhook_queues_a_job(client: TestClient, forge: FakeForge) -> None:
    response = post_event(client, forge, [EVENT])
    assert response.status_code == 202
    assert len(response.json()["queued"]) == 1


def test_duplicate_delivery_is_ignored(client: TestClient, forge: FakeForge) -> None:
    assert len(post_event(client, forge, [EVENT]).json()["queued"]) == 1
    assert post_event(client, forge, [EVENT]).json()["queued"] == []


def test_unsigned_webhook_rejected(client: TestClient, forge: FakeForge) -> None:
    assert post_event(client, forge, [EVENT], sign=False).status_code == 401


def test_a_webhook_that_is_too_large_is_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("reviewbyrobot.app.MAX_WEBHOOK_BYTES", 10)
    assert client.post("/webhooks/fake", content=b"x" * 11).status_code == 413


def test_unknown_forge_404(client: TestClient) -> None:
    assert client.post("/webhooks/gitlab", content=b"[]").status_code == 404
