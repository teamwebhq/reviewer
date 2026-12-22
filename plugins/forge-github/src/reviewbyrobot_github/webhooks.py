"""Translates GitHub webhook payloads into the core's events."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

from reviewbyrobot.domain import CommentRef, PullRequestRef, RepoRef, ThreadRef
from reviewbyrobot.events import (
    BranchPushed,
    CommandIssued,
    CommentReplied,
    ForgeEvent,
    PullRequestChanged,
)

_COMMAND = re.compile(r"^/reviewer[ \t]+(\S+)[ \t]*(.*)$", re.MULTILINE)
_ACTIONS = {
    "opened": "opened",
    "synchronize": "updated",
    "ready_for_review": "ready_for_review",
    "reopened": "reopened",
    "closed": "closed",
}


def valid_signature(secret: str, body: bytes, signature: str) -> bool:
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


def repo_ref(payload: dict[str, Any]) -> RepoRef:
    repo = payload["repository"]
    return RepoRef(forge="github", owner=repo["owner"]["login"], name=repo["name"])


def is_bot(payload: dict[str, Any]) -> bool:
    return payload["sender"].get("type") == "Bot"


def translate(
    event: str, delivery_id: str, payload: dict[str, Any], *, by_self: bool
) -> list[ForgeEvent]:
    """The events a webhook stands for. Most webhooks mean nothing to the core: []."""
    action = payload.get("action")
    match event:
        case "pull_request":
            retargeted = action == "edited" and "base" in payload.get("changes", {})
            change = "updated" if retargeted else _ACTIONS.get(action or "")
            if change is None:
                return []
            pr = payload["pull_request"]
            return [
                PullRequestChanged(
                    delivery_id=delivery_id,
                    pr=PullRequestRef(repo=repo_ref(payload), number=pr["number"]),
                    action=change,  # type: ignore[arg-type]
                    actor=payload["sender"]["login"],
                    head_sha=pr["head"]["sha"],
                    by_self=by_self,
                )
            ]
        case "pull_request_review_comment" if action == "created" and not is_bot(payload):
            comment = payload["comment"]
            root = comment.get("in_reply_to_id")
            if root is None:
                return []
            pr_ref = PullRequestRef(
                repo=repo_ref(payload), number=payload["pull_request"]["number"]
            )
            # GitHub reports every reply as a reply to the thread's first comment.
            thread = ThreadRef(pr=pr_ref, id=str(root))
            return [
                CommentReplied(
                    delivery_id=delivery_id,
                    comment=CommentRef(pr=pr_ref, id=str(comment["id"]), thread=thread),
                    in_reply_to=CommentRef(pr=pr_ref, id=str(root), thread=thread),
                    author=comment["user"]["login"],
                    body=comment["body"],
                )
            ]
        case "issue_comment" if action == "created" and not is_bot(payload):
            issue = payload["issue"]
            if "pull_request" not in issue:
                return []
            pr = PullRequestRef(repo=repo_ref(payload), number=issue["number"])
            at = CommentRef(pr=pr, id=str(payload["comment"]["id"]))
            return _command(delivery_id, pr, payload["comment"], at)
        case "pull_request_review" if action == "submitted" and not is_bot(payload):
            pr = PullRequestRef(repo=repo_ref(payload), number=payload["pull_request"]["number"])
            return _command(delivery_id, pr, payload["review"], None)  # it takes no reactions
        case "push":
            ref = payload["ref"]
            if payload.get("deleted") or not ref.startswith("refs/heads/"):
                return []
            return [
                BranchPushed(
                    delivery_id=delivery_id,
                    repo=repo_ref(payload),
                    branch=ref.removeprefix("refs/heads/"),
                    sha=payload["after"],
                    actor=payload["sender"]["login"],
                    by_self=by_self,
                )
            ]
    return []


def _command(
    delivery_id: str, pr: PullRequestRef, comment: dict[str, Any], at: CommentRef | None
) -> list[ForgeEvent]:
    match = _COMMAND.search((comment.get("body") or "").replace("\r\n", "\n"))
    if not match:
        return []
    return [
        CommandIssued(
            delivery_id=delivery_id,
            pr=pr,
            author=comment["user"]["login"],
            command=match[1].lower(),
            args=match[2].strip(),
            comment=at,
        )
    ]
