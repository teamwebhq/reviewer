from __future__ import annotations

import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

sys.path.insert(0, str(Path(__file__).parent))

from fake_github import FakeGitHub  # noqa: E402
from reviewbyrobot_github import GitHubForge  # noqa: E402

from reviewbyrobot.domain import PullRequest, PullRequestRef, RepoRef  # noqa: E402

REPO = RepoRef(forge="github", owner="acme", name="app")
PR = PullRequestRef(repo=REPO, number=1)


@pytest.fixture(scope="session")
def private_key() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode()


@pytest.fixture
def github() -> FakeGitHub:
    return FakeGitHub()


@pytest.fixture
def forge(github: FakeGitHub, private_key: str) -> GitHubForge:
    return GitHubForge(
        {"app_id": "42", "private_key": private_key, "webhook_secret": "hush"},
        transport=github.transport,
    )


@pytest.fixture
async def pull_request(forge: GitHubForge) -> PullRequest:
    return await forge.get_pull_request(PR)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    async def instantly(_seconds: float) -> None:
        return None

    monkeypatch.setattr("reviewbyrobot_github.forge.asyncio.sleep", instantly)
