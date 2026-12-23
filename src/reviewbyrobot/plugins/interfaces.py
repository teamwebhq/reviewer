"""The plugin interfaces. The core depends on these and on `reviewbyrobot.domain` only.

Every plugin, in-process (Python entry point) or out-of-process (JSON-RPC over stdio),
implements one of these protocols. Conformance suites in `tests/conformance` check that
an implementation behaves the way the core expects.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from reviewbyrobot.domain import (
    AgentResult,
    AgentTask,
    BranchTip,
    CheckStatus,
    CloneCredentials,
    CommentRef,
    CommitRef,
    ExecEvent,
    Finding,
    Merge,
    Mergeability,
    Patch,
    Permission,
    PullRequest,
    PullRequestRef,
    RepoInfo,
    RepoRef,
    Resources,
    Sandbox,
    SetupRedirect,
    SetupResult,
    SetupStep,
    SnapshotRef,
    ThreadComment,
    ThreadRef,
)
from reviewbyrobot.events import ForgeEvent
from reviewbyrobot.plugins.capabilities import Capability


class PluginError(Exception):
    """Raised by a plugin (or the out-of-process bridge) when an operation fails."""


class UnsupportedOperation(PluginError):
    """The plugin does not have the capability needed for this operation."""


class HeadMoved(PluginError):
    """The pull request's branch has commits newer than the ones this work was based on."""


class WebhookRejected(PluginError):
    """A webhook failed verification or is not something the forge plugin understands."""


@runtime_checkable
class Plugin(Protocol):
    name: str
    capabilities: frozenset[Capability]

    def setup_steps(self) -> list[SetupStep]: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class RedirectSetup(Protocol):
    """Implemented by plugins that have a setup step with `redirect_flow`."""

    def setup_redirect(
        self,
        step_id: str,
        values: Mapping[str, str],
        *,
        base_url: str,
        callback_url: str,
        state: str,
    ) -> SetupRedirect:
        """Where to send the installer. The other site must return `state` to `callback_url`."""
        ...

    async def finish_setup(self, step_id: str, params: Mapping[str, str]) -> SetupResult: ...


@runtime_checkable
class SignIn(Protocol):
    """Implemented by forges that people can sign in with (OAuth 2, with PKCE)."""

    @property
    def sign_in_label(self) -> str:
        """What people call the forge. Empty while signing in isn't set up."""
        ...

    @property
    def sign_in_icon(self) -> str:
        """For the button: an SVG path on a grid of 16 by 16, or empty."""
        ...

    def sign_in_url(
        self, *, callback_url: str, state: str, code_challenge: str, choose_account: bool
    ) -> str:
        """Where to send someone. The forge returns `state` and a `code` to `callback_url`."""
        ...

    async def finish_sign_in(self, code: str, *, callback_url: str, code_verifier: str) -> str:
        """The name of the account, as `Forge.permission` takes it."""
        ...


@runtime_checkable
class Forge(Plugin, Protocol):
    async def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> list[ForgeEvent]: ...

    async def list_repos(self) -> list[RepoInfo]:
        """Every repository the forge connection gives access to, archived ones excepted."""
        ...

    async def clone_credentials(
        self, repo: RepoRef, *, write: bool = False
    ) -> CloneCredentials: ...

    async def get_pull_request(self, ref: PullRequestRef) -> PullRequest: ...

    async def list_open_pull_requests(
        self, repo: RepoRef, *, base_branch: str | None = None
    ) -> list[PullRequestRef]: ...

    async def post_review(
        self, pr: PullRequest, summary: str, findings: list[Finding]
    ) -> dict[str, CommentRef]:
        """Post findings as one review. Returns finding id -> comment. A finding the forge
        can't anchor to the diff is posted without a thread, never dropped. Each comment
        includes the finding's `next_step`."""
        ...

    async def get_thread(self, thread: ThreadRef) -> list[ThreadComment]:
        """The thread's comments, oldest first. The first is the one that started it."""
        ...

    async def acknowledge(self, comment: CommentRef) -> None:
        """Show that a comment was seen, for instance with a reaction. Must not raise when that
        isn't possible: nothing depends on it."""
        ...

    async def reply(self, to: CommentRef, body: str) -> CommentRef: ...

    async def comment(
        self, pr: PullRequestRef, body: str, *, sticky_key: str | None = None
    ) -> CommentRef:
        """Comment on the pull request itself. With a `sticky_key`, edit the earlier comment
        that has the same key, if there is one."""
        ...

    async def resolve_thread(self, thread: ThreadRef) -> None: ...

    async def push(self, pr: PullRequest, patches: list[Patch]) -> list[CommitRef]:
        """Add one commit per patch on top of `pr.head_sha`, never forcing, and return them in
        order. Raises `HeadMoved` if the branch has moved on, and `UnsupportedOperation` if it
        can't be pushed to."""
        ...

    async def push_merge(self, pr: PullRequest, merge: Merge) -> CommitRef:
        """Add a merge commit with `pr.head_sha` and the base commit as its parents. Raises like
        `push`."""
        ...

    async def default_branch(self, repo: RepoRef) -> BranchTip: ...

    async def propose(
        self, base: BranchTip, *, branch: str, patch: Patch, title: str, body: str
    ) -> PullRequestRef:
        """Commit a patch on top of `base` to a new branch, and open a pull request for it."""
        ...

    async def mergeability(self, pr: PullRequestRef) -> Mergeability: ...

    async def set_status(self, pr: PullRequest, status: CheckStatus) -> None: ...

    async def permission(self, repo: RepoRef, user: str) -> Permission:
        """What someone may do. Reading counts too, for example because it is public."""
        ...


@runtime_checkable
class SandboxProvider(Plugin, Protocol):
    async def create(
        self,
        *,
        labels: Mapping[str, str],
        resources: Resources,
        from_snapshot: SnapshotRef | None = None,
        expose_port: int | None = None,
    ) -> Sandbox: ...

    def exec(
        self,
        sandbox: Sandbox,
        command: str,
        *,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
        timeout_s: int = 600,
    ) -> AsyncIterator[ExecEvent]:
        """Run a shell command, streaming output. The last event has kind "exit"."""
        ...

    async def read_file(self, sandbox: Sandbox, path: str) -> bytes: ...

    async def write_file(self, sandbox: Sandbox, path: str, data: bytes) -> None: ...

    async def snapshot(self, sandbox: Sandbox, name: str) -> SnapshotRef:
        """Capture the sandbox's disk. Use unique names: a provider may replace an earlier
        snapshot that has the same one."""
        ...

    async def delete_snapshot(self, snapshot: SnapshotRef) -> None:
        """Delete a snapshot. Deleting one that is already gone is not an error."""
        ...

    async def fork(
        self, sandbox: Sandbox, *, labels: Mapping[str, str], resources: Resources
    ) -> Sandbox: ...

    async def destroy(self, sandbox: Sandbox) -> None: ...

    async def list(self, *, labels: Mapping[str, str]) -> list[Sandbox]: ...


@runtime_checkable
class Agent(Plugin, Protocol):
    def install_commands(self) -> list[str]:
        """Shell commands that make the agent CLI available in a sandbox (may be empty)."""
        ...

    async def run(
        self, sandboxes: SandboxProvider, sandbox: Sandbox, task: AgentTask
    ) -> AgentResult:
        """Run a task. A run that fails is a result with `ok=False`, not an exception. The
        repository is trusted: its own agent configuration and instructions apply."""
        ...

    async def complete(self, prompt: str, output_schema: dict[str, Any]) -> dict[str, Any]:
        """A light, tool-less call made from the control plane (e.g. classifying a reply)."""
        ...


@runtime_checkable
class Watchable(Protocol):
    """Implemented by agents that can tell what they are doing while a task runs."""

    async def activity(self, sandboxes: SandboxProvider, sandbox: Sandbox) -> list[str]:
        """The latest steps of the task that runs in this sandbox, oldest first, in a short line
        each. Without our own credentials. Empty if there is nothing to tell."""
        ...


@runtime_checkable
class ArtifactStore(Plugin, Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...

    async def get(self, key: str) -> bytes: ...

    async def url(self, key: str, ttl_s: int = 3600) -> str: ...

    async def keys(self, prefix: str) -> dict[str, datetime]:
        """What is stored under a prefix, and when (with a time zone) it was put there."""
        ...

    async def delete(self, key: str) -> None:
        """Fine if it is gone already."""
        ...
