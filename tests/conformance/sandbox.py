from __future__ import annotations

from uuid import uuid4

import pytest

from reviewbyrobot.domain import ExecResult, Resources, Sandbox
from reviewbyrobot.plugins import Capability, PluginError, SandboxProvider

RES = Resources(cpu=1, memory_gb=1)


async def run(
    provider: SandboxProvider, sandbox: Sandbox, command: str, **kwargs: object
) -> ExecResult:
    out, err, code = [], [], None
    async for event in provider.exec(sandbox, command, **kwargs):  # type: ignore[arg-type]
        if event.kind == "stdout":
            out.append(event.data)
        elif event.kind == "stderr":
            err.append(event.data)
        else:
            assert code is None, "more than one exit event"
            code = event.exit_code
    assert code is not None, "exec stream ended without an exit event"
    return ExecResult(exit_code=code, stdout="".join(out), stderr="".join(err))


class SandboxConformance:
    """Requires a `provider` fixture yielding a configured SandboxProvider."""

    async def test_implements_interface(self, provider: SandboxProvider) -> None:
        assert isinstance(provider, SandboxProvider)
        assert isinstance(provider.capabilities, frozenset)
        assert provider.name

    async def test_exec_streams_output_and_exit_code(self, provider: SandboxProvider) -> None:
        sb = await provider.create(labels={"test": "exec"}, resources=RES)
        try:
            ok = await run(provider, sb, "echo hello; echo oops >&2")
            assert ok.exit_code == 0
            assert ok.stdout == "hello\n"
            assert ok.stderr == "oops\n"
            failed = await run(provider, sb, "exit 7")
            assert failed.exit_code == 7
        finally:
            await provider.destroy(sb)

    async def test_exec_env_and_cwd(self, provider: SandboxProvider) -> None:
        sb = await provider.create(labels={"test": "env"}, resources=RES)
        try:
            await run(provider, sb, "mkdir -p work/sub")
            result = await run(
                provider, sb, 'echo "$GREETING"; pwd', env={"GREETING": "hi"}, cwd="work/sub"
            )
            lines = result.stdout.splitlines()
            assert lines[0] == "hi"
            assert lines[1].endswith("work/sub")
        finally:
            await provider.destroy(sb)

    async def test_exec_timeout_fails(self, provider: SandboxProvider) -> None:
        sb = await provider.create(labels={"test": "timeout"}, resources=RES)
        try:
            result = await run(provider, sb, "sleep 30", timeout_s=1)
            assert result.exit_code != 0
        finally:
            await provider.destroy(sb)

    async def test_files_round_trip(self, provider: SandboxProvider) -> None:
        sb = await provider.create(labels={"test": "files"}, resources=RES)
        try:
            payload = bytes(range(256)) * 4
            await provider.write_file(sb, "dir/blob.bin", payload)
            assert await provider.read_file(sb, "dir/blob.bin") == payload
            result = await run(provider, sb, "wc -c < dir/blob.bin")
            assert result.stdout.strip() == str(len(payload))
            with pytest.raises(PluginError):
                await provider.read_file(sb, "does/not/exist")
        finally:
            await provider.destroy(sb)

    async def test_snapshot_boots_new_sandboxes(self, provider: SandboxProvider) -> None:
        if Capability.SNAPSHOT not in provider.capabilities:
            pytest.skip("provider has no SNAPSHOT capability")
        sb = await provider.create(labels={"test": "snap"}, resources=RES)
        try:
            await provider.write_file(sb, "seed.txt", b"seeded")
            snap = await provider.snapshot(sb, f"conformance-{uuid4().hex[:12]}")
            await provider.write_file(sb, "after.txt", b"later")
            clones = [
                await provider.create(
                    labels={"test": "snap-clone"}, resources=RES, from_snapshot=snap
                )
                for _ in range(2)
            ]
            try:
                for clone in clones:
                    assert await provider.read_file(clone, "seed.txt") == b"seeded"
                    with pytest.raises(PluginError):
                        await provider.read_file(clone, "after.txt")
            finally:
                for clone in clones:
                    await provider.destroy(clone)
                await provider.delete_snapshot(snap)
            await provider.delete_snapshot(snap)  # already gone: not an error
            with pytest.raises(PluginError):
                await provider.create(labels={}, resources=RES, from_snapshot=snap)
        finally:
            await provider.destroy(sb)

    async def test_fork_copies_state(self, provider: SandboxProvider) -> None:
        if Capability.FORK not in provider.capabilities:
            pytest.skip("provider has no FORK capability")
        sb = await provider.create(labels={"test": "fork"}, resources=RES)
        try:
            await provider.write_file(sb, "state.txt", b"v1")
            copy = await provider.fork(sb, labels={"test": "fork-copy"}, resources=RES)
            try:
                await provider.write_file(sb, "state.txt", b"v2")
                assert await provider.read_file(copy, "state.txt") == b"v1"
                assert copy.labels == {"test": "fork-copy"}
            finally:
                await provider.destroy(copy)
        finally:
            await provider.destroy(sb)

    async def test_list_by_labels_and_destroy(self, provider: SandboxProvider) -> None:
        a = await provider.create(labels={"suite": "list", "job": "a"}, resources=RES)
        b = await provider.create(labels={"suite": "list", "job": "b"}, resources=RES)
        try:
            ids = {s.id for s in await provider.list(labels={"suite": "list"})}
            assert {a.id, b.id} <= ids
            only_a = await provider.list(labels={"suite": "list", "job": "a"})
            assert [s.id for s in only_a] == [a.id]
        finally:
            await provider.destroy(a)
            await provider.destroy(b)
        assert await provider.list(labels={"suite": "list"}) == []
