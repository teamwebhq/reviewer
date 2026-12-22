"""Pushes with real git, to a local repository."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from reviewbyrobot_github import GitHubForge
from reviewbyrobot_github.git import Identity, _environment

from reviewbyrobot.domain import Merge, Patch, PullRequest
from reviewbyrobot.plugins import HeadMoved, PluginError


def git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Alice",
        "GIT_AUTHOR_EMAIL": "a@example.com",
        "GIT_COMMITTER_NAME": "Alice",
        "GIT_COMMITTER_EMAIL": "a@example.com",
    }
    done = subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


class Origin:
    def __init__(self, tmp: Path) -> None:
        self.bare, self.work = tmp / "origin.git", tmp / "work"
        git(tmp, "init", "-q", "--bare", "-b", "main", str(self.bare))
        git(self.bare, "config", "uploadpack.allowFilter", "true")
        git(self.bare, "config", "uploadpack.allowAnySHA1InWant", "true")
        git(tmp, "init", "-q", "-b", "feature", str(self.work))
        self.commit("first", {"app.py": "one\n", "docs/big.txt": "untouched\n"})
        self.head = self.commit("second", {"app.py": "one\ntwo\n"})
        git(self.work, "push", "-q", str(self.bare), "feature")

    def commit(self, message: str, files: dict[str, str | bytes]) -> str:
        for name, content in files.items():
            path = self.work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode() if isinstance(content, str) else content)
        return self.commit_all(message)

    def commit_all(self, message: str) -> str:
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", message)
        return git(self.work, "rev-parse", "HEAD")

    def patches(self) -> list[Patch]:
        """Everything committed since the push, as a sandbox would hand it over."""
        shas = git(self.work, "rev-list", "--reverse", f"{self.head}..HEAD").split()
        return [
            Patch(
                message=git(self.work, "log", "-1", "--format=%B", sha),
                mbox=git(self.work, "format-patch", "-1", "--stdout", "--binary", sha) + "\n",
            )
            for sha in shas
        ]


@pytest.fixture
def origin(tmp_path: Path) -> Origin:
    return Origin(tmp_path)


@pytest.fixture
def forge(forge: GitHubForge, origin: Origin, monkeypatch: pytest.MonkeyPatch) -> GitHubForge:
    monkeypatch.setattr(forge, "_git_url", lambda _repo: f"file://{origin.bare}")
    return forge


@pytest.fixture
def pr(pull_request: PullRequest, origin: Origin) -> PullRequest:
    return pull_request.model_copy(update={"head_sha": origin.head})


async def test_one_commit_per_patch(forge: GitHubForge, origin: Origin, pr: PullRequest) -> None:
    origin.commit("Fix one\n\nBecause é.", {"app.py": "ONE\ntwo\n"})
    origin.commit("Fix two", {"app.py": "ONE\nTWO\n", "new/data.bin": bytes(range(256))})
    want = git(origin.work, "rev-parse", "HEAD^{tree}")
    first, pushed = await forge.push(pr, origin.patches())
    assert git(origin.bare, "rev-parse", "feature~1") == first.sha

    assert git(origin.bare, "rev-parse", "feature") == pushed.sha
    assert git(origin.bare, "rev-parse", "feature^{tree}") == want
    assert git(origin.bare, "rev-parse", "feature~2") == origin.head
    assert git(origin.bare, "log", "-2", "--format=%s", "feature") == "Fix two\nFix one"
    assert "Because é." in git(origin.bare, "log", "-1", "--format=%B", "feature~1")
    author = git(origin.bare, "log", "-1", "--format=%an <%ae>", "feature")
    assert author == ("test-reviewer[bot] <99+test-reviewer[bot]@users.noreply.github.com>")
    git(origin.bare, "fsck", "--strict")


async def test_propose(forge: GitHubForge, origin: Origin, pr: PullRequest, github) -> None:
    github.head_sha = origin.head
    tip = await forge.default_branch(pr.ref.repo)
    assert (tip.name, tip.sha) == ("main", origin.head)
    git(origin.work, "push", "-q", str(origin.bare), "feature:main")
    origin.commit("Add it", {".reviewer.yml": "x\n"})
    [patch] = origin.patches()
    ref = await forge.propose(tip, branch="reviewer/new", patch=patch, title="T", body="B")
    assert ref.number == 151
    assert github.opened == [{"title": "T", "head": "reviewer/new", "base": "main", "body": "B"}]
    assert git(origin.bare, "rev-parse", "reviewer/new~1") == origin.head
    assert git(origin.bare, "rev-parse", "main") == origin.head


async def test_merge(forge: GitHubForge, origin: Origin, pr: PullRequest) -> None:
    git(origin.work, "checkout", "-q", "-b", "main", "HEAD~1")
    origin.commit("base", {"app.py": "one\nthree\n", "docs/big.txt": "changed\n", "é.txt": "x\n"})
    base = origin.commit("more", {"new/data.bin": bytes(range(256))})
    git(origin.work, "push", "-q", str(origin.bare), "main")
    # What the sandbox does: merge, resolve, and describe the result as a diff from the base.
    git(origin.work, "checkout", "-q", "feature")
    with pytest.raises(subprocess.CalledProcessError):
        git(origin.work, "merge", "-q", "--no-commit", "main")
    (origin.work / "app.py").write_text("one\ntwo\nthree\n")
    git(origin.work, "add", "-A")
    want = git(origin.work, "write-tree")
    diff = git(origin.work, "diff", "--cached", "--binary", "--full-index", base) + "\n"
    # The base branch may move on meanwhile.
    git(origin.work, "commit", "-qm", "local")
    git(origin.work, "checkout", "-q", "main")
    origin.commit("later", {"later.txt": "x\n"})
    git(origin.work, "push", "-q", str(origin.bare), "main")

    pushed = await forge.push_merge(pr, Merge(message="Merge main", base_sha=base, diff=diff))
    assert git(origin.bare, "rev-parse", "feature") == pushed.sha
    assert git(origin.bare, "rev-parse", "feature^{tree}") == want
    assert git(origin.bare, "log", "-1", "--format=%P", "feature") == f"{origin.head} {base}"
    git(origin.bare, "fsck", "--strict")
    with pytest.raises(HeadMoved):
        await forge.push_merge(pr, Merge(message="again", base_sha=base, diff=diff))


async def test_refuses_when_the_branch_moved(
    forge: GitHubForge, origin: Origin, pr: PullRequest
) -> None:
    origin.commit("fix", {"app.py": "ONE\ntwo\n"})
    patches = origin.patches()
    git(origin.work, "reset", "-q", "--hard", origin.head)
    newer = origin.commit("someone else's work", {"other.py": "x\n"})
    git(origin.work, "push", "-q", str(origin.bare), "feature")
    with pytest.raises(HeadMoved):
        await forge.push(pr, patches)
    assert git(origin.bare, "rev-parse", "feature") == newer


async def test_nothing_is_pushed_if_one_patch_fails(
    forge: GitHubForge, origin: Origin, pr: PullRequest
) -> None:
    origin.commit("fine", {"app.py": "ONE\ntwo\n"})
    broken = Patch(message="broken", mbox=origin.patches()[0].mbox.replace("-one", "-absent"))
    with pytest.raises(PluginError, match="git apply failed"):
        await forge.push(pr, [*origin.patches(), broken])
    with pytest.raises(PluginError, match="nothing to push"):
        await forge.push(pr, [])
    assert git(origin.bare, "rev-parse", "feature") == origin.head


async def test_hostile_patches_stay_inside_the_repository(
    forge: GitHubForge, origin: Origin, pr: PullRequest, tmp_path: Path
) -> None:
    def patch(path: str) -> Patch:
        diff = (
            f"diff --git a/{path} b/{path}\nnew file mode 100755\n--- /dev/null\n+++ b/{path}\n"
            "@@ -0,0 +1 @@\n+pwned\n"
        )
        return Patch(message="x", mbox=f"From: a <a@b>\nSubject: x\n\n---\n{diff}")

    for path in ("../outside", ".git/hooks/post-commit", "a/../../outside"):
        with pytest.raises(PluginError):
            await forge.push(pr, [patch(path)])

    # A symlink out of the repository, then a write through it.
    target = tmp_path / "victim"
    target.mkdir()
    (origin.work / "link").symlink_to(target)
    origin.commit_all("link")
    with pytest.raises(PluginError):
        await forge.push(pr, [*origin.patches(), patch("link/file")])
    assert list(target.iterdir()) == []
    assert git(origin.bare, "rev-parse", "feature") == origin.head


async def test_what_a_sandbox_says_is_never_an_option_of_git(
    forge: GitHubForge, origin: Origin, pr: PullRequest, tmp_path: Path
) -> None:
    made = tmp_path / "made"
    for base in (f"--upload-pack=touch {made}", "--output=x", "main", origin.head[:12], ""):
        with pytest.raises(PluginError, match="not a commit id"):
            await forge.push_merge(pr, Merge(message="m", base_sha=base, diff=""))
    origin.commit("fix", {"app.py": "ONE\ntwo\n"})
    for branch in ("--mirror", "a..b", "a b", "a:b", ""):
        moved = pr.model_copy(update={"head_branch": branch})
        with pytest.raises(PluginError, match="not a branch name"):
            await forge.push(moved, origin.patches())
    with pytest.raises(PluginError, match="not a commit id"):
        await forge.push(pr.model_copy(update={"head_sha": "-q"}), origin.patches())
    assert not made.exists() and git(origin.bare, "rev-parse", "feature") == origin.head


def test_token_is_not_on_the_command_line(tmp_path: Path) -> None:
    author = Identity("n", "e")
    env = _environment(tmp_path, "https://github.com/acme/app.git", "ghs_secret", author)
    assert "ghs_secret" not in str(env)  # only base64, in a header limited to this repository
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/acme/app.git.extraHeader"
