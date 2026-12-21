"""The plugin interfaces. The core depends on these and on `pr_reviewer.domain` only.

Every plugin, in-process (Python entry point) or out-of-process (JSON-RPC over stdio),
implements one of these protocols. Conformance suites in `tests/conformance` check that
an implementation behaves the way the core expects.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from typing import Any, Protocol, runtime_checkable

from pr_reviewer.domain import (
    AgentResult,
    AgentTask,
    CheckStatus,
    CloneCredentials,
    CommentRef,
    CommitRef,
    ExecEvent,
    Finding,
    Mergeability,
    Patch,
    Permission,
    PullRequest,
    PullRequestRef,
    RepoRef,
    Resources,
    Sandbox,
    SetupStep,
    SnapshotRef,
    ThreadRef,
)
from pr_reviewer.events import ForgeEvent
from pr_reviewer.plugins.capabilities import Capability


class PluginError(Exception):
    """Raised by a plugin (or the out-of-process bridge) when an operation fails."""


class UnsupportedOperation(PluginError):
    """The plugin does not have the capability needed for this operation."""


class WebhookRejected(PluginError):
    """A webhook failed verification or is not something the forge plugin understands."""


@runtime_checkable
class Plugin(Protocol):
    name: str
    capabilities: frozenset[Capability]

    def setup_steps(self) -> list[SetupStep]: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class Forge(Plugin, Protocol):
    async def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> list[ForgeEvent]: ...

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
        """Post findings as one review. Returns finding id -> comment."""
        ...

    async def reply(self, to: CommentRef, body: str) -> CommentRef: ...

    async def comment(
        self, pr: PullRequestRef, body: str, *, sticky_key: str | None = None
    ) -> CommentRef: ...

    async def resolve_thread(self, thread: ThreadRef) -> None: ...

    async def push(self, pr: PullRequest, patches: list[Patch]) -> CommitRef: ...

    async def mergeability(self, pr: PullRequestRef) -> Mergeability: ...

    async def set_status(self, pr: PullRequest, status: CheckStatus) -> None: ...

    async def permission(self, repo: RepoRef, user: str) -> Permission: ...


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
    ) -> AgentResult: ...

    async def complete(self, prompt: str, output_schema: dict[str, Any]) -> dict[str, Any]:
        """A light, tool-less call made from the control plane (e.g. classifying a reply)."""
        ...


@runtime_checkable
class ArtifactStore(Plugin, Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...

    async def get(self, key: str) -> bytes: ...

    async def url(self, key: str, ttl_s: int = 3600) -> str: ...
