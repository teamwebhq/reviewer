"""Turns patches from a sandbox into commits and pushes them.

This runs in the control plane, next to its secrets, on content that a pull request controls.
So it never checks files out: patches go straight into git's index. There is then no working
tree for a hook, a filter or a symlink to act on. git's own configuration is ignored too.
"""

from __future__ import annotations

import asyncio
import base64
import os
import re
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from reviewbyrobot.domain import Merge, Patch
from reviewbyrobot.plugins import HeadMoved, PluginError, UnsupportedOperation

TIMEOUT_S = 300
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _commit(value: str) -> str:
    """A commit's full id. Some of these come out of a sandbox, and git would read anything that
    starts with a dash as an option."""
    if not _COMMIT.fullmatch(value):
        raise PluginError(f"not a commit id: {value[:80]!r}")
    return value


def _branch(name: str) -> str:
    if not name or name.startswith("-") or ".." in name or re.search(r"[\x00-\x20~^:?*\[\\]", name):
        raise PluginError(f"not a branch name: {name[:80]!r}")
    return name


@dataclass(frozen=True)
class Identity:
    name: str
    email: str


class _Git:
    def __init__(self, directory: Path, env: dict[str, str]) -> None:
        self.directory = directory
        self.env = env

    async def __call__(self, *args: str, stdin: str | None = None) -> str:
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=self.directory,
            env=self.env,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.timeout(TIMEOUT_S):
                out, err = await proc.communicate(
                    None if stdin is None else stdin.encode(errors="surrogateescape")
                )
        except TimeoutError:
            raise PluginError(f"git {args[0]} timed out after {TIMEOUT_S} s") from None
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode:
            raise PluginError(f"git {args[0]} failed: {err.decode(errors='replace').strip()}")
        return out.decode(errors="replace").strip()


def _environment(home: Path, url: str, token: str | None, author: Identity) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": author.name,
        "GIT_AUTHOR_EMAIL": author.email,
        "GIT_COMMITTER_NAME": author.name,
        "GIT_COMMITTER_EMAIL": author.email,
    }
    if token:
        # Passed through the environment, because command lines are visible to other processes.
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env |= {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"http.{url}.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
        }
    return env


@asynccontextmanager
async def _clone(
    url: str, token: str | None, branch: str, expected_head: str, author: Identity
) -> AsyncIterator[_Git]:
    _commit(expected_head), _branch(branch)
    with tempfile.TemporaryDirectory(prefix="reviewbyrobot-push-") as tmp:
        home = Path(tmp)
        repo = home / "repo.git"
        repo.mkdir()
        git = _Git(repo, _environment(home, url, token, author))
        await git("init", "--quiet", "--bare")
        await git("remote", "add", "origin", url)
        await _fetch(git, f"refs/heads/{branch}")
        head = await git("rev-parse", "FETCH_HEAD")
        if head != expected_head:
            raise HeadMoved(f"{branch} is at {head[:12]}, not {expected_head[:12]}")
        yield git


async def _fetch(git: _Git, what: str) -> None:
    # Only one commit, without file contents. git fetches the few files that a patch touches when
    # it needs them.
    await git("fetch", "--quiet", "--depth=1", "--no-tags", "--filter=blob:none", "origin", what)


async def _push(git: _Git, commit: str, branch: str) -> None:
    try:
        await git("push", "--quiet", "origin", f"{commit}:refs/heads/{branch}")
    except PluginError as exc:
        if "fetch first" in str(exc) or "non-fast-forward" in str(exc):
            raise HeadMoved(f"{branch} moved while pushing") from exc
        if "`workflows` permission" in str(exc):
            raise UnsupportedOperation(
                "it changes a GitHub Actions workflow, which this GitHub App has no permission for"
            ) from exc
        if "GH006" in str(exc) or "GH013" in str(exc):
            raise UnsupportedOperation("the branch's protection rules don't allow it") from exc
        raise


async def push_patches(
    url: str,
    token: str | None,
    *,
    branch: str,
    expected_head: str,
    patches: list[Patch],
    author: Identity,
    new_branch: str | None = None,
) -> list[str]:
    """Commit each patch on top of `expected_head` and push, to a new branch if one is given.
    Returns the new commits."""
    if not patches:
        raise PluginError("nothing to push")
    if new_branch is not None:
        _branch(new_branch)
    async with _clone(url, token, branch, expected_head, author) as git:
        commits = [expected_head]
        await git("read-tree", expected_head)
        for patch in patches:
            diff, message = git.directory.parent / "diff", git.directory.parent / "message"
            # Splits the diff from the mail around it, so that diff-like text in the commit
            # message can't be applied.
            await git("mailinfo", str(message), str(diff), stdin=patch.mbox)
            await git("apply", "--cached", "--whitespace=nowarn", str(diff))
            tree = await git("write-tree", "--missing-ok")
            args = ("commit-tree", tree, "-p", commits[-1], "-F", "-")
            commits.append(await git(*args, stdin=patch.message))
        await _push(git, commits[-1], new_branch or branch)
        return commits[1:]


async def push_merge(
    url: str,
    token: str | None,
    *,
    branch: str,
    expected_head: str,
    merge: Merge,
    author: Identity,
) -> str:
    """Push a merge commit of `expected_head` and the base commit. Returns it."""
    _commit(merge.base_sha)
    async with _clone(url, token, branch, expected_head, author) as git:
        await _fetch(git, merge.base_sha)
        await git("read-tree", merge.base_sha)
        if merge.diff:  # empty if the pull request adds nothing to the base any more
            await git("apply", "--cached", "--whitespace=nowarn", "-", stdin=merge.diff)
        tree = await git("write-tree", "--missing-ok")
        parents = ("-p", expected_head, "-p", merge.base_sha)
        commit = await git("commit-tree", tree, *parents, "-F", "-", stdin=merge.message)
        await _push(git, commit, branch)
        return commit
