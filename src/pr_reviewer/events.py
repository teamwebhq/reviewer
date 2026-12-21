"""Normalized events that forge plugins produce from their webhooks."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from pr_reviewer.domain import CommentRef, PullRequestRef, RepoRef


class _Event(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    delivery_id: str


class PullRequestChanged(_Event):
    type: Literal["pull_request_changed"] = "pull_request_changed"
    pr: PullRequestRef
    action: Literal["opened", "updated", "ready_for_review", "reopened", "closed"]
    actor: str
    head_sha: str


class CommentReplied(_Event):
    type: Literal["comment_replied"] = "comment_replied"
    comment: CommentRef
    in_reply_to: CommentRef
    author: str
    body: str


class CommandIssued(_Event):
    type: Literal["command_issued"] = "command_issued"
    pr: PullRequestRef
    author: str
    command: str
    args: str = ""


class BranchPushed(_Event):
    type: Literal["branch_pushed"] = "branch_pushed"
    repo: RepoRef
    branch: str
    sha: str
    actor: str


ForgeEvent = PullRequestChanged | CommentReplied | CommandIssued | BranchPushed
