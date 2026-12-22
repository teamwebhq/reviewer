from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import pytest
from reviewbyrobot_github import GitHubForge

from reviewbyrobot.events import BranchPushed, CommandIssued, CommentReplied, PullRequestChanged
from reviewbyrobot.plugins import WebhookRejected

ALICE = {"login": "alice", "type": "User"}
SELF = {"login": "test-reviewer[bot]", "type": "Bot"}
OTHER_BOT = {"login": "dependabot[bot]", "type": "Bot"}
BASE = {
    "repository": {"name": "app", "owner": {"login": "acme"}},
    "installation": {"id": 7},
    "sender": ALICE,
}


async def deliver(forge: GitHubForge, event: str, payload: dict[str, Any], secret: str = "hush"):
    body = json.dumps({**BASE, **payload}).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    headers = {
        "X-Hub-Signature-256": signature,
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": "d-1",
    }
    return await forge.parse_webhook(headers, body)


def pull_request(action: str, **extra: Any) -> dict[str, Any]:
    return {"action": action, "pull_request": {"number": 1, "head": {"sha": "abc"}}, **extra}


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("opened", "opened"),
        ("synchronize", "updated"),
        ("ready_for_review", "ready_for_review"),
        ("reopened", "reopened"),
        ("closed", "closed"),
    ],
)
async def test_pull_request(forge: GitHubForge, action: str, expected: str) -> None:
    [event] = await deliver(forge, "pull_request", pull_request(action))
    assert isinstance(event, PullRequestChanged)
    assert (event.action, event.head_sha, event.actor) == (expected, "abc", "alice")
    assert not event.by_self


async def test_pull_request_edits_matter_only_when_retargeted(forge: GitHubForge) -> None:
    renamed = pull_request("edited", changes={"title": {"from": "x"}})
    assert await deliver(forge, "pull_request", renamed) == []
    [event] = await deliver(forge, "pull_request", pull_request("edited", changes={"base": {}}))
    assert event.action == "updated"


async def test_own_pushes_are_marked(forge: GitHubForge) -> None:
    [own] = await deliver(forge, "pull_request", {**pull_request("synchronize"), "sender": SELF})
    [other] = await deliver(
        forge, "pull_request", {**pull_request("synchronize"), "sender": OTHER_BOT}
    )
    assert own.by_self and not other.by_self


def review_comment(**extra: Any) -> dict[str, Any]:
    comment = {"id": 11, "in_reply_to_id": 10, "user": ALICE, "body": "not a bug"}
    return {
        "action": "created",
        "pull_request": {"number": 1},
        "comment": {**comment, **extra},
    }


async def test_reply_in_thread(forge: GitHubForge) -> None:
    [event] = await deliver(forge, "pull_request_review_comment", review_comment())
    assert isinstance(event, CommentReplied)
    assert (event.comment.id, event.in_reply_to.id, event.body) == ("11", "10", "not a bug")
    assert event.comment.thread and event.comment.thread.id == "10"
    new_thread = review_comment(in_reply_to_id=None)
    assert await deliver(forge, "pull_request_review_comment", new_thread) == []


@pytest.mark.parametrize("sender", [SELF, OTHER_BOT])
async def test_bots_are_never_answered(forge: GitHubForge, sender: dict[str, str]) -> None:
    reply = {**review_comment(), "sender": sender}
    assert await deliver(forge, "pull_request_review_comment", reply) == []
    command = {**issue_comment("/reviewer fix"), "sender": sender}
    assert await deliver(forge, "issue_comment", command) == []


def issue_comment(body: str, *, on_pr: bool = True) -> dict[str, Any]:
    issue: dict[str, Any] = {"number": 1}
    if on_pr:
        issue["pull_request"] = {}
    return {"action": "created", "issue": issue, "comment": {"id": 5, "user": ALICE, "body": body}}


async def test_commands(forge: GitHubForge) -> None:
    body = "Thanks!\r\n/reviewer Fix all of it \r\nbye"
    [event] = await deliver(forge, "issue_comment", issue_comment(body))
    assert isinstance(event, CommandIssued)
    assert (event.command, event.args, event.author) == ("fix", "all of it", "alice")
    assert event.comment and (event.comment.id, event.comment.thread) == ("5", None)
    review = {
        "action": "submitted",
        "pull_request": {"number": 1},
        "review": {"user": ALICE, "body": "/reviewer review"},
    }
    [event] = await deliver(forge, "pull_request_review", review)
    assert (event.command, event.args, event.comment) == ("review", "", None)


async def test_not_commands(forge: GitHubForge) -> None:
    for body in ("nice", "> /reviewer fix", "try /reviewer fix", "/reviewers fix", "/reviewer"):
        assert await deliver(forge, "issue_comment", issue_comment(body)) == [], body
    assert await deliver(forge, "issue_comment", issue_comment("/reviewer fix", on_pr=False)) == []
    empty = {"action": "submitted", "pull_request": {"number": 1}, "review": {"body": None}}
    assert await deliver(forge, "pull_request_review", empty) == []


async def test_push(forge: GitHubForge) -> None:
    [event] = await deliver(forge, "push", {"ref": "refs/heads/feat/x", "after": "abc"})
    assert isinstance(event, BranchPushed)
    assert (event.branch, event.sha) == ("feat/x", "abc")
    assert await deliver(forge, "push", {"ref": "refs/tags/v1", "after": "abc"}) == []
    gone = {"ref": "refs/heads/x", "after": "0" * 40, "deleted": True}
    assert await deliver(forge, "push", gone) == []


async def test_other_events_are_ignored(forge: GitHubForge) -> None:
    assert await deliver(forge, "ping", {"zen": "hm"}) == []


async def test_rejections(forge: GitHubForge) -> None:
    with pytest.raises(WebhookRejected, match="signature"):
        await deliver(forge, "push", {}, secret="wrong")
    with pytest.raises(WebhookRejected, match="unexpected push payload"):
        await deliver(forge, "push", {})
    with pytest.raises(WebhookRejected, match="no webhook secret"):
        await deliver(GitHubForge(), "push", {}, secret="")
