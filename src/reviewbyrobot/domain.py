"""Normalized domain types shared by the core and every plugin.

No forge-, sandbox- or agent-specific type crosses the plugin boundary; plugins translate
their platform's objects into these. All types are pydantic models so they serialize
cleanly over the JSON-RPC bridge used by out-of-process plugins.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --- Forge -------------------------------------------------------------------------------


class RepoRef(_Model):
    forge: str
    owner: str
    name: str

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"


class RepoInfo(_Model):
    ref: RepoRef
    private: bool = False


class BranchTip(_Model):
    repo: RepoRef
    name: str
    sha: str


class PullRequestRef(_Model):
    repo: RepoRef
    number: int


class PullRequest(_Model):
    ref: PullRequestRef
    title: str
    body: str = ""
    author: str
    head_sha: str
    head_branch: str
    base_sha: str
    base_branch: str
    is_draft: bool = False
    is_fork: bool = False
    is_open: bool = True
    url: str | None = None  # its page on the forge


class ThreadRef(_Model):
    pr: PullRequestRef
    id: str


class CommentRef(_Model):
    pr: PullRequestRef
    id: str
    thread: ThreadRef | None = None


class ThreadComment(_Model):
    author: str
    body: str
    by_self: bool = False  # written by the reviewer's own account


class CommitRef(_Model):
    repo: RepoRef
    sha: str


class Mergeability(StrEnum):
    MERGEABLE = "mergeable"
    CONFLICTING = "conflicting"
    UNKNOWN = "unknown"


class Permission(StrEnum):
    NONE = "none"
    READ = "read"
    WRITE = "write"
    ADMIN = "admin"


class CheckState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    NEUTRAL = "neutral"
    FAILURE = "failure"


class CheckStatus(_Model):
    state: CheckState
    title: str
    summary: str = ""
    details_url: str | None = None


class CloneCredentials(_Model):
    url: str
    username: str | None = None
    token: str | None = None
    expires_at: str | None = None
    write: bool = False


class Patch(_Model):
    """A commit produced in a sandbox, as `git format-patch` output."""

    message: str
    mbox: str
    finding_id: str | None = None


class Merge(_Model):
    """A merge of the base branch into a pull request's branch, produced in a sandbox."""

    message: str
    base_sha: str
    diff: str  # `git diff --binary --full-index` from the base commit to the merged result


class Finding(_Model):
    id: str
    file: str
    line: int
    end_line: int | None = None
    severity: int = Field(ge=0, le=100)
    confidence: int = Field(ge=0, le=100)
    category: str
    title: str
    body: str
    proposed_fix: str | None = None
    next_step: str = ""  # who does something about it now, for the end of the comment


# --- Sandbox -----------------------------------------------------------------------------


class Resources(_Model):
    cpu: float = 2
    memory_gb: float = 4


class SnapshotRef(_Model):
    provider: str
    id: str
    name: str


class Sandbox(_Model):
    provider: str
    id: str
    labels: dict[str, str] = {}
    public_url: str | None = None


class ExecEvent(_Model):
    kind: Literal["stdout", "stderr", "exit"]
    data: str = ""
    exit_code: int | None = None


class ExecResult(_Model):
    exit_code: int
    stdout: str
    stderr: str


# --- Agent -------------------------------------------------------------------------------


class AgentTaskKind(StrEnum):
    REVIEW = "review"
    ANSWER = "answer"
    FIX = "fix"
    RESOLVE_CONFLICTS = "resolve_conflicts"
    WALKTHROUGH = "walkthrough"
    CONFIGURE = "configure"  # write the file that says how to run the app
    EXPLORE = "explore"  # try out the running app with a browser


class Skill(_Model):
    """Instructions that the agent loads when a task calls for them."""

    name: str
    model_config = ConfigDict(ser_json_bytes="base64", val_json_bytes="base64")

    description: str  # when to use it
    content: str
    files: dict[str, bytes] = {}  # what else is in its folder, by relative path


class AgentTask(_Model):
    """An agent-neutral unit of work. The core writes the prompt and the output schema;
    the agent plugin turns this into its own CLI invocation."""

    kind: AgentTaskKind
    workdir: str
    prompt: str
    output_schema: dict[str, Any]
    # The plugin makes these available the way its agent expects skills.
    skills: list[Skill] = []
    model: str | None = None
    # Whether the task is to change files. The agent always has a shell, to run tests and git,
    # so without this the core must ignore any changes it finds rather than assume none.
    allow_edits: bool = False
    timeout_s: int = 3600
    max_cost_usd: float | None = None


class AgentUsage(_Model):
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    model: str | None = None  # what did the work, as the agent calls it

    def plus(self, other: AgentUsage) -> AgentUsage:
        costs = [c for c in (self.cost_usd, other.cost_usd) if c is not None]
        return AgentUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cost_usd=sum(costs) if costs else None,
            model=other.model or self.model,
        )


class AgentResult(_Model):
    ok: bool
    output: dict[str, Any] | None = None
    error: str | None = None
    transcript: str = ""
    usage: AgentUsage = AgentUsage()


# --- Setup -------------------------------------------------------------------------------


class SetupField(_Model):
    name: str
    label: str
    secret: bool = True
    required: bool = True
    help: str = ""
    help_url: str | None = None
    max_length: int | None = None
    # Values to choose from, for a field that takes any. The form starts with the first.
    suggestions: list[str] = []


class SetupStep(_Model):
    """Something a plugin needs from the person installing the reviewer, collected by the
    setup wizard and stored encrypted."""

    id: str
    title: str
    fields: list[SetupField] = []
    # The step finishes on another site (e.g. GitHub's App Manifest flow). The plugin must
    # implement `RedirectSetup`; the fields are inputs to the redirect and aren't stored.
    redirect_flow: bool = False
    # What this step is set to now, if the plugin can say so in a few words. Never a secret.
    current: str = ""
    # Where its account's picture can be changed, if it has one. The wizard offers some to upload.
    logo_url: str | None = None
    # Where the account is given access to repositories, if that is done on the other site,
    # and what a button there should say. Shown wherever repositories may be missing.
    install_url: str | None = None
    install_label: str = "Give it access"


class SetupRedirect(_Model):
    """A form the installer's browser POSTs to another site."""

    url: str
    fields: dict[str, str] = {}


class SetupResult(_Model):
    options: dict[str, str]  # stored encrypted, and passed to the plugin from now on
    message: str = ""
    next_url: str | None = None  # where the installer should go next, if anywhere
    next_label: str = "Next step"  # what that step is, said as a button would say it
    logo_url: str | None = None  # as in SetupStep
