"""In-memory and local fakes of every plugin kind.

Used by the core's tests and as reference implementations of the interfaces. The fake
sandbox runs real shell commands in a temporary directory on the host, so it is for tests
and local development only: it provides no isolation at all.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import itertools
import json
import shutil
import tempfile
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from pydantic import TypeAdapter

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
    SetupField,
    SetupStep,
    SnapshotRef,
    ThreadComment,
    ThreadRef,
)
from reviewbyrobot.events import ForgeEvent
from reviewbyrobot.plugins.capabilities import Capability
from reviewbyrobot.plugins.interfaces import PluginError, WebhookRejected

_events = TypeAdapter(list[ForgeEvent])


# --- Sandbox -----------------------------------------------------------------------------


class FakeSandboxProvider:
    """Each sandbox is a directory; commands run with `bash -c` inside it."""

    name = "fake"
    capabilities = frozenset({Capability.SNAPSHOT, Capability.FORK})

    def __init__(self, options: Mapping[str, str] | None = None) -> None:
        options = options or {}
        self._base = Path(options.get("root") or tempfile.mkdtemp(prefix="reviewbyrobot-fake-"))
        (self._base / "sandboxes").mkdir(parents=True, exist_ok=True)
        (self._base / "snapshots").mkdir(parents=True, exist_ok=True)
        self._sandboxes: dict[str, Sandbox] = {}
        self._ids = itertools.count(1)

    def setup_steps(self) -> list[SetupStep]:
        return []

    async def aclose(self) -> None:
        shutil.rmtree(self._base, ignore_errors=True)

    def _root(self, sandbox: Sandbox) -> Path:
        if sandbox.id not in self._sandboxes:
            raise PluginError(f"unknown sandbox {sandbox.id}")
        return self._base / "sandboxes" / sandbox.id

    def _path(self, sandbox: Sandbox, path: str) -> Path:
        root = self._root(sandbox).resolve()
        target = (root / path.lstrip("/")).resolve()
        if not target.is_relative_to(root):
            raise PluginError(f"path escapes sandbox: {path}")
        return target

    def _new(self, labels: Mapping[str, str]) -> tuple[Sandbox, Path]:
        sandbox = Sandbox(provider=self.name, id=f"sb-{next(self._ids)}", labels=dict(labels))
        self._sandboxes[sandbox.id] = sandbox
        return sandbox, self._base / "sandboxes" / sandbox.id

    async def create(
        self,
        *,
        labels: Mapping[str, str],
        resources: Resources,
        from_snapshot: SnapshotRef | None = None,
        expose_port: int | None = None,
    ) -> Sandbox:
        sandbox, root = self._new(labels)
        if from_snapshot is None:
            root.mkdir(parents=True)
        else:
            source = self._base / "snapshots" / from_snapshot.id
            if not source.is_dir():
                del self._sandboxes[sandbox.id]
                raise PluginError(f"unknown snapshot {from_snapshot.id}")
            await asyncio.to_thread(shutil.copytree, source, root, symlinks=True)
        return sandbox

    async def exec(
        self,
        sandbox: Sandbox,
        command: str,
        *,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
        timeout_s: int = 600,
    ) -> AsyncIterator[ExecEvent]:
        workdir = self._path(sandbox, cwd) if cwd else self._root(sandbox)
        proc = await asyncio.create_subprocess_exec(
            "bash",
            "-c",
            command,
            cwd=workdir,
            env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", **(env or {})},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        queue: asyncio.Queue[ExecEvent | None] = asyncio.Queue()

        async def pump(stream: asyncio.StreamReader, kind: str) -> None:
            while chunk := await stream.read(65536):
                await queue.put(ExecEvent(kind=kind, data=chunk.decode(errors="replace")))
            await queue.put(None)

        assert proc.stdout and proc.stderr
        pumps = [
            asyncio.create_task(pump(proc.stdout, "stdout")),
            asyncio.create_task(pump(proc.stderr, "stderr")),
        ]
        try:
            async with asyncio.timeout(timeout_s):
                open_streams = 2
                while open_streams:
                    event = await queue.get()
                    if event is None:
                        open_streams -= 1
                    else:
                        yield event
                exit_code = await proc.wait()
        except TimeoutError:
            proc.kill()
            await proc.wait()
            exit_code = 124
        finally:
            for task in pumps:
                task.cancel()
            if proc.returncode is None:
                proc.kill()
                with contextlib.suppress(ProcessLookupError):
                    await proc.wait()
        yield ExecEvent(kind="exit", exit_code=exit_code)

    async def read_file(self, sandbox: Sandbox, path: str) -> bytes:
        target = self._path(sandbox, path)
        if not target.is_file():
            raise PluginError(f"no such file: {path}")
        return target.read_bytes()

    async def write_file(self, sandbox: Sandbox, path: str, data: bytes) -> None:
        target = self._path(sandbox, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    async def snapshot(self, sandbox: Sandbox, name: str) -> SnapshotRef:
        snap_id = f"snap-{hashlib.sha256(f'{sandbox.id}:{name}'.encode()).hexdigest()[:12]}"
        dest = self._base / "snapshots" / snap_id
        if dest.exists():
            shutil.rmtree(dest)
        await asyncio.to_thread(shutil.copytree, self._root(sandbox), dest, symlinks=True)
        return SnapshotRef(provider=self.name, id=snap_id, name=name)

    async def delete_snapshot(self, snapshot: SnapshotRef) -> None:
        shutil.rmtree(self._base / "snapshots" / snapshot.id, ignore_errors=True)

    async def fork(
        self, sandbox: Sandbox, *, labels: Mapping[str, str], resources: Resources
    ) -> Sandbox:
        source = self._root(sandbox)
        new, root = self._new(labels)
        await asyncio.to_thread(shutil.copytree, source, root, symlinks=True)
        return new

    async def destroy(self, sandbox: Sandbox) -> None:
        if self._sandboxes.pop(sandbox.id, None) is not None:
            shutil.rmtree(self._base / "sandboxes" / sandbox.id, ignore_errors=True)

    async def list(self, *, labels: Mapping[str, str]) -> list[Sandbox]:
        return [
            sb
            for sb in self._sandboxes.values()
            if all(sb.labels.get(k) == v for k, v in labels.items())
        ]


# --- Forge -------------------------------------------------------------------------------


class FakeForge:
    """Records everything the core asks it to do. Webhooks are normalized events posted as
    JSON, signed with HMAC-SHA256 of the body under `X-Fake-Signature`."""

    name = "fake"
    capabilities = frozenset(
        {Capability.THREAD_RESOLVE, Capability.CHECKS, Capability.INLINE_REVIEW}
    )

    def __init__(self, options: Mapping[str, str] | None = None) -> None:
        options = options or {}
        self.webhook_secret = options.get("webhook_secret", "fake-secret").encode()
        self.repos: list[RepoInfo] = []
        self.pull_requests: dict[PullRequestRef, PullRequest] = {}
        self.permissions: dict[tuple[RepoRef, str], Permission] = {}
        self.mergeable: dict[PullRequestRef, Mergeability] = {}
        self.reviews: list[tuple[PullRequestRef, str, list[Finding]]] = []
        self.comments: list[tuple[CommentRef, str]] = []
        self.replies: list[tuple[ThreadRef, ThreadComment]] = []  # by people, for tests to fill
        self.acknowledged: list[CommentRef] = []
        self.resolved: set[ThreadRef] = set()
        self.pushes: list[tuple[PullRequestRef, list[Patch]]] = []
        self.proposals: list[tuple[Patch, str]] = []
        self.merges: list[tuple[PullRequestRef, Merge]] = []
        self.statuses: list[tuple[PullRequestRef, CheckStatus]] = []
        self._ids = itertools.count(1)
        self._sticky: dict[tuple[PullRequestRef, str], CommentRef] = {}
        self.sign_in_label = ""  # tests switch it on
        self.sign_in_icon = ""

    def setup_steps(self) -> list[SetupStep]:
        return [
            SetupStep(
                id="webhook",
                title="Webhook secret",
                fields=[SetupField(name="webhook_secret", label="Webhook secret")],
            )
        ]

    async def aclose(self) -> None:
        return None

    def sign_in_url(
        self, *, callback_url: str, state: str, code_challenge: str, choose_account: bool
    ) -> str:
        query = {"back": callback_url, "state": state, "challenge": code_challenge}
        return f"https://fake.test/sign-in?{urlencode(query)}{'&choose' * choose_account}"

    async def finish_sign_in(self, code: str, *, callback_url: str, code_verifier: str) -> str:
        """The code is the name of whoever signs in."""
        if not code:
            raise PluginError("that code is no good")
        return code

    def sign(self, body: bytes) -> str:
        return hmac.new(self.webhook_secret, body, hashlib.sha256).hexdigest()

    async def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> list[ForgeEvent]:
        signature = {k.lower(): v for k, v in headers.items()}.get("x-fake-signature", "")
        if not hmac.compare_digest(signature, self.sign(body)):
            raise WebhookRejected("bad signature")
        try:
            return _events.validate_python(json.loads(body))
        except ValueError as exc:
            raise WebhookRejected(str(exc)) from exc

    async def list_repos(self) -> list[RepoInfo]:
        listed = {info.ref: info for info in self.repos}
        for ref in self.pull_requests:
            listed.setdefault(ref.repo, RepoInfo(ref=ref.repo))
        return list(listed.values())

    async def clone_credentials(self, repo: RepoRef, *, write: bool = False) -> CloneCredentials:
        return CloneCredentials(url=f"file:///fake/{repo.full_name}.git", write=write)

    async def get_pull_request(self, ref: PullRequestRef) -> PullRequest:
        try:
            return self.pull_requests[ref]
        except KeyError:
            raise PluginError(f"unknown pull request {ref}") from None

    async def list_open_pull_requests(
        self, repo: RepoRef, *, base_branch: str | None = None
    ) -> list[PullRequestRef]:
        return [
            ref
            for ref, pr in self.pull_requests.items()
            if ref.repo == repo and (base_branch is None or pr.base_branch == base_branch)
        ]

    def _comment_ref(self, pr: PullRequestRef, *, threaded: bool) -> CommentRef:
        comment_id = str(next(self._ids))
        thread = ThreadRef(pr=pr, id=f"t{comment_id}") if threaded else None
        return CommentRef(pr=pr, id=comment_id, thread=thread)

    async def post_review(
        self, pr: PullRequest, summary: str, findings: list[Finding]
    ) -> dict[str, CommentRef]:
        self.reviews.append((pr.ref, summary, findings))
        refs = {}
        for finding in findings:
            ref = self._comment_ref(pr.ref, threaded=True)
            self.comments.append((ref, f"{finding.body}\n\n{finding.next_step}".strip()))
            refs[finding.id] = ref
        return refs

    async def get_thread(self, thread: ThreadRef) -> list[ThreadComment]:
        own = [
            ThreadComment(author="reviewer", body=body, by_self=True)
            for ref, body in self.comments
            if ref.thread == thread
        ]
        if not own:
            raise PluginError(f"unknown thread {thread}")
        return own + [comment for of, comment in self.replies if of == thread]

    async def acknowledge(self, comment: CommentRef) -> None:
        self.acknowledged.append(comment)

    async def reply(self, to: CommentRef, body: str) -> CommentRef:
        ref = CommentRef(pr=to.pr, id=str(next(self._ids)), thread=to.thread)
        self.comments.append((ref, body))
        return ref

    async def comment(
        self, pr: PullRequestRef, body: str, *, sticky_key: str | None = None
    ) -> CommentRef:
        ref = self._sticky.get((pr, sticky_key or "")) or self._comment_ref(pr, threaded=False)
        if sticky_key:
            self._sticky[(pr, sticky_key)] = ref
        self.comments.append((ref, body))
        return ref

    async def resolve_thread(self, thread: ThreadRef) -> None:
        self.resolved.add(thread)

    async def push(self, pr: PullRequest, patches: list[Patch]) -> list[CommitRef]:
        self.pushes.append((pr.ref, patches))
        shas = [hashlib.sha1(p.mbox.encode()).hexdigest() for p in patches]
        return [CommitRef(repo=pr.ref.repo, sha=sha) for sha in shas]

    async def push_merge(self, pr: PullRequest, merge: Merge) -> CommitRef:
        self.merges.append((pr.ref, merge))
        return CommitRef(repo=pr.ref.repo, sha=hashlib.sha1(merge.diff.encode()).hexdigest())

    async def default_branch(self, repo: RepoRef) -> BranchTip:
        return BranchTip(repo=repo, name="main", sha="0" * 40)

    async def propose(
        self, base: BranchTip, *, branch: str, patch: Patch, title: str, body: str
    ) -> PullRequestRef:
        self.proposals.append((patch, body))
        ref = PullRequestRef(repo=base.repo, number=1000 + len(self.proposals))
        self.pull_requests[ref] = PullRequest(
            ref=ref,
            title=title,
            body=body,
            author="reviewer",
            head_sha=hashlib.sha1(patch.mbox.encode()).hexdigest(),
            head_branch=branch,
            base_sha=base.sha,
            base_branch=base.name,
            url=f"https://forge.example/{base.repo.full_name}/{ref.number}",
        )
        return ref

    async def mergeability(self, pr: PullRequestRef) -> Mergeability:
        return self.mergeable.get(pr, Mergeability.MERGEABLE)

    async def set_status(self, pr: PullRequest, status: CheckStatus) -> None:
        self.statuses.append((pr.ref, status))

    async def permission(self, repo: RepoRef, user: str) -> Permission:
        return self.permissions.get((repo, user), Permission.READ)


# --- Agent -------------------------------------------------------------------------------


class FakeAgent:
    """Returns scripted outputs per task kind (or for `complete`, under the key "complete")."""

    name = "fake"
    capabilities = frozenset({Capability.STRUCTURED_OUTPUT})

    def __init__(self, options: Mapping[str, str] | None = None) -> None:
        self.responses: dict[str, dict[str, Any]] = {}
        self.tasks: list[AgentTask] = []

    def setup_steps(self) -> list[SetupStep]:
        return []

    async def aclose(self) -> None:
        return None

    def install_commands(self) -> list[str]:
        return []

    async def run(self, sandboxes: Any, sandbox: Sandbox, task: AgentTask) -> AgentResult:
        self.tasks.append(task)
        output = self.responses.get(task.kind.value)
        if output is None:
            return AgentResult(ok=False, error=f"no scripted response for {task.kind}")
        return AgentResult(ok=True, output=output)

    async def complete(self, prompt: str, output_schema: dict[str, Any]) -> dict[str, Any]:
        if "complete" not in self.responses:
            raise PluginError("no scripted response for complete")
        return self.responses["complete"]


# --- Artifact store ----------------------------------------------------------------------


class MemoryArtifactStore:
    name = "memory"
    capabilities: frozenset[Capability] = frozenset()

    def __init__(self, options: Mapping[str, str] | None = None) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.stored_at: dict[str, datetime] = {}

    def setup_steps(self) -> list[SetupStep]:
        return []

    async def aclose(self) -> None:
        return None

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = (data, content_type)
        self.stored_at[key] = datetime.now(UTC)

    async def get(self, key: str) -> bytes:
        try:
            return self.objects[key][0]
        except KeyError:
            raise PluginError(f"no such artifact: {key}") from None

    async def url(self, key: str, ttl_s: int = 3600) -> str:
        return f"memory://{key}"

    async def keys(self, prefix: str) -> dict[str, datetime]:
        return {key: at for key, at in self.stored_at.items() if key.startswith(prefix)}

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)
        self.stored_at.pop(key, None)
