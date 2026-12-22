"""The forge suite on real GitHub.

Set REVIEWBYROBOT_TEST_GITHUB_REPO=owner/name to a throwaway repository that the App is
installed on. The App's credentials come from the reviewer's own database, where the setup
wizard put them (DATABASE_PATH and ENCRYPTION_KEY, or .env). Each run opens a pull request,
and closes it and deletes its branch at the end.
"""

from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from reviewbyrobot_github import GitHubForge

from reviewbyrobot.config import Settings
from reviewbyrobot.db import make_engine, make_sessionmaker
from reviewbyrobot.domain import (
    CheckState,
    CheckStatus,
    Finding,
    Merge,
    Mergeability,
    Patch,
    Permission,
    PullRequest,
    PullRequestRef,
    RepoRef,
)
from reviewbyrobot.plugin_settings import PluginSettings
from reviewbyrobot.plugins import HeadMoved
from tests.conformance.forge import ForgeConformance

TARGET = os.environ.get("REVIEWBYROBOT_TEST_GITHUB_REPO", "")
CONTENT = "".join(f"line {n}\n" for n in range(1, 41))

pytestmark = [
    pytest.mark.skipif(not TARGET, reason="set REVIEWBYROBOT_TEST_GITHUB_REPO to run on GitHub"),
    pytest.mark.asyncio(loop_scope="class"),
]


@pytest.fixture
def no_waiting() -> None:
    """Replaces the fixture that skips sleeps: real GitHub needs the time."""


@pytest.mark.asyncio(loop_scope="class")
class TestLiveGitHub(ForgeConformance):
    @pytest_asyncio.fixture(scope="class", loop_scope="class")
    async def live_forge(self):
        settings = Settings()
        engine = make_engine(settings.database_path)
        store = PluginSettings(make_sessionmaker(engine), settings.encryption_key)
        options = await store.get("forge", "github")
        await engine.dispose()
        assert options, "create the GitHub App in the setup wizard first"
        return GitHubForge(options)

    @pytest_asyncio.fixture(scope="class", loop_scope="class")
    async def live_pr(self, live_forge: GitHubForge):
        owner, name = TARGET.split("/")
        repo = RepoRef(forge="github", owner=owner, name=name)
        api = live_forge._api
        base = (await api.repo(repo, "GET", ""))["default_branch"]
        base_sha = (await api.repo(repo, "GET", f"/git/ref/heads/{base}"))["object"]["sha"]
        branch = f"reviewer-test-{uuid4().hex[:8]}"
        await api.repo(
            repo, "POST", "/git/refs", json={"ref": f"refs/heads/{branch}", "sha": base_sha}
        )
        number = None
        try:
            existing = await api.repo(repo, "GET", "/contents/", params={"ref": branch})
            sha = next((f["sha"] for f in existing if f["path"] == "app.py"), None)
            await api.repo(
                repo,
                "PUT",
                "/contents/app.py",
                json={
                    "message": "Add a file",
                    **({"sha": sha} if sha else {}),
                    "branch": branch,
                    "content": base64.b64encode(CONTENT.encode()).decode(),
                },
            )
            pr = await api.repo(
                repo,
                "POST",
                "/pulls",
                json={"title": "Reviewer test run", "head": branch, "base": base},
            )
            number = pr["number"]
            yield await live_forge.get_pull_request(PullRequestRef(repo=repo, number=number))
        finally:
            if number:
                await api.repo(repo, "PATCH", f"/pulls/{number}", json={"state": "closed"})
            await api.repo(repo, "DELETE", f"/git/refs/heads/{branch}")

    @pytest.fixture
    def forge(self, live_forge: GitHubForge) -> GitHubForge:
        return live_forge

    @pytest.fixture
    def pull_request(self, live_pr: PullRequest) -> PullRequest:
        return live_pr

    @staticmethod
    def finding(id: str, file: str, line: int, end_line: int | None = None) -> Finding:
        return Finding(
            id=id,
            file=file,
            line=line,
            end_line=end_line,
            severity=60,
            confidence=90,
            category="bug",
            title=f"Example finding: {id}",
            body="Posted by the live test suite.",
            proposed_fix="Nothing to fix.",
        )

    async def test_findings_land_in_the_right_places(
        self, forge: GitHubForge, pull_request: PullRequest
    ) -> None:
        file = "app.py"
        refs = await forge.post_review(
            pull_request,
            "Live test review.",
            [
                self.finding("one-line", file, 3),
                self.finding("range", file, 5, 8),
                self.finding("off-diff", file, 4000),
                self.finding("other-file", "not/in/this/pr.py", 1),
            ],
        )
        repo = pull_request.ref.repo
        placed = {
            key: await forge._api.repo(repo, "GET", f"/pulls/comments/{ref.id}")
            for key, ref in refs.items()
            if ref.thread
        }
        assert set(placed) == {"one-line", "range", "off-diff"}
        assert placed["one-line"]["line"] == 3
        assert (placed["range"]["start_line"], placed["range"]["line"]) == (5, 8)
        assert placed["off-diff"]["subject_type"] == "file"

    async def test_resolve_really_resolves(
        self, forge: GitHubForge, pull_request: PullRequest
    ) -> None:
        file = "app.py"
        refs = await forge.post_review(pull_request, "s", [self.finding("res", file, 10)])
        thread = refs["res"].thread
        assert thread
        await forge.resolve_thread(thread)
        repo = pull_request.ref.repo
        data = await forge._api.graphql(
            repo,
            "query($o: String!, $n: String!, $p: Int!) { repository(owner: $o, name: $n) {"
            " pullRequest(number: $p) { reviewThreads(last: 1) { nodes { isResolved } } } } }",
            o=repo.owner,
            n=repo.name,
            p=pull_request.ref.number,
        )
        nodes = data["repository"]["pullRequest"]["reviewThreads"]["nodes"]
        assert nodes == [{"isResolved": True}]

    async def test_status_mergeability_and_permissions(
        self, forge: GitHubForge, pull_request: PullRequest
    ) -> None:
        for state in (CheckState.RUNNING, CheckState.SUCCESS, CheckState.RUNNING):
            await forge.set_status(pull_request, CheckStatus(state=state, title=state.value))
        await forge.set_status(
            pull_request, CheckStatus(state=CheckState.NEUTRAL, title="Done", summary="*Done.*")
        )
        repo = pull_request.ref.repo
        assert await forge.mergeability(pull_request.ref) is Mergeability.MERGEABLE
        assert await forge.permission(repo, repo.owner) is Permission.ADMIN
        assert await forge.permission(repo, "octocat") in (Permission.NONE, Permission.READ)
        assert pull_request.ref in await forge.list_open_pull_requests(repo)

    async def test_push_and_read_only_clone(
        self, forge: GitHubForge, pull_request: PullRequest, tmp_path: Path
    ) -> None:
        def git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
            command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args]
            return subprocess.run(
                command, cwd=tmp_path, check=check, capture_output=True, text=True
            )

        # What a sandbox gets: a read-only clone, from which it hands back a patch.
        creds = await forge.clone_credentials(pull_request.ref.repo)
        url = creds.url.replace("https://", f"https://{creds.username}:{creds.token}@")
        git("clone", "-q", "--branch", pull_request.head_branch, url, ".")
        assert git("rev-parse", "HEAD").stdout.strip() == pull_request.head_sha
        path = tmp_path / "app.py"
        path.write_text(CONTENT.replace("line 3\n", "line three\n"))
        git("commit", "-qam", "Spell out three")
        assert git("push", "-q", "origin", "HEAD", check=False).returncode != 0
        patch = Patch(message="Spell out three", mbox=git("format-patch", "-1", "--stdout").stdout)

        [pushed] = await forge.push(pull_request, [patch])
        updated = await forge._api.repo(pull_request.ref.repo, "GET", f"/commits/{pushed.sha}")
        assert updated["parents"][0]["sha"] == pull_request.head_sha
        assert updated["author"]["login"] == await forge._login()
        with pytest.raises(HeadMoved):
            await forge.push(pull_request, [patch])

    async def test_push_merge(
        self, forge: GitHubForge, pull_request: PullRequest, tmp_path: Path
    ) -> None:
        def git(*args: str) -> str:
            command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args]
            done = subprocess.run(command, cwd=tmp_path, check=True, capture_output=True, text=True)
            return done.stdout

        pr = await forge.get_pull_request(pull_request.ref)
        creds = await forge.clone_credentials(pr.ref.repo)
        url = creds.url.replace("https://", f"https://{creds.username}:{creds.token}@")
        git("clone", "-q", "--branch", pr.head_branch, url, ".")
        base = git("rev-parse", f"origin/{pr.base_branch}").strip()
        diff = git("diff", "--binary", "--full-index", base, "HEAD")
        pushed = await forge.push_merge(pr, Merge(message="Merge", base_sha=base, diff=diff))
        commit = await forge._api.repo(pr.ref.repo, "GET", f"/commits/{pushed.sha}")
        assert [p["sha"] for p in commit["parents"]] == [pr.head_sha, base]
        assert commit["commit"]["tree"]["sha"] == git("rev-parse", "HEAD^{tree}").strip()
