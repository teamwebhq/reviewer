from __future__ import annotations

import pytest
from fake_github import FakeGitHub
from reviewbyrobot_github import GitHubForge
from reviewbyrobot_github.diff import commentable_lines

from reviewbyrobot.domain import (
    CheckState,
    CheckStatus,
    Finding,
    Mergeability,
    Permission,
    PullRequest,
    PullRequestRef,
    RepoRef,
    ThreadRef,
)
from reviewbyrobot.plugins import PluginError, UnsupportedOperation
from reviewbyrobot.plugins.loader import load
from tests.conformance.forge import ForgeConformance

REPO = RepoRef(forge="github", owner="acme", name="app")


def finding(id: str, file: str, line: int, end_line: int | None = None) -> Finding:
    return Finding(
        id=id,
        file=file,
        line=line,
        end_line=end_line,
        severity=50,
        confidence=80,
        category="bug",
        title=f"Finding {id}",
        body="Body",
    )


class TestGitHubConformance(ForgeConformance):
    """The shared forge suite, against the fake API."""


async def test_is_registered_and_loads_unconfigured() -> None:
    forge = await load("forge", "github")
    assert [s.id for s in forge.setup_steps()] == ["github-app"]
    with pytest.raises(PluginError, match="not set up"):
        await forge.permission(REPO, "alice")


async def test_lists_every_page_of_repositories(forge: GitHubForge, github: FakeGitHub) -> None:
    repos = await forge.list_repos()
    assert len(repos) == 121 and all(r.private for r in repos)
    assert "acme/old" not in [r.ref.full_name for r in repos]
    # The list also says which installation each belongs to, so nothing has to look that up.
    await forge.permission(REPO, "alice")
    assert not github.calls("GET", "/repos/acme/app/installation")


def test_commentable_lines() -> None:
    patch = (
        "@@ -1,2 +1,2 @@ def f():\n a\n-b\n+c\n\\ No newline at end of file\n@@ -9 +9,2 @@\n+d\n e"
    )
    assert commentable_lines(patch) == {1: 1, 2: 1, 9: 2, 10: 2}
    assert commentable_lines("") == {}


async def test_review_places_findings_where_github_allows(
    forge: GitHubForge, github: FakeGitHub, pull_request: PullRequest
) -> None:
    refs = await forge.post_review(
        pull_request,
        "summary",
        [
            finding("range", "app.py", 2, 4),
            finding("across-hunks", "app.py", 4, 21),
            finding("off-diff", "app.py", 500),
            finding("binary", "logo.png", 1),
            finding("other-file", "untouched.py", 3),
        ],
    )
    assert set(refs) == {"range", "across-hunks", "off-diff", "binary", "other-file"}
    ranged, across, off_diff, binary = github.review_comments
    assert (ranged["start_line"], ranged["line"]) == (2, 4)
    assert across["line"] == 4 and "start_line" not in across
    assert off_diff["subject_type"] == binary["subject_type"] == "file"
    assert "line 500" in off_diff["body"]
    # Nothing in the diff to attach to: an ordinary comment, which has no thread.
    assert refs["other-file"].thread is None
    assert "`untouched.py`, line 3" in github.issue_comments[0]["body"]
    assert len(github.calls("POST", "/pulls/1/reviews")) == 1


async def test_review_survives_github_rejecting_a_line(
    forge: GitHubForge, github: FakeGitHub, pull_request: PullRequest
) -> None:
    github.reject_lines = True
    refs = await forge.post_review(pull_request, "summary", [finding("a", "app.py", 2)])
    assert refs["a"].thread is not None
    assert github.review_comments[0]["subject_type"] == "file"


async def test_review_without_findings_or_summary(
    forge: GitHubForge, github: FakeGitHub, pull_request: PullRequest
) -> None:
    assert await forge.post_review(pull_request, "", []) == {}


async def test_long_bodies_keep_their_marker(
    forge: GitHubForge, github: FakeGitHub, pull_request: PullRequest
) -> None:
    long = finding("long", "app.py", 2).model_copy(update={"body": "x" * 100_000})
    assert set(await forge.post_review(pull_request, "s", [long])) == {"long"}
    assert len(github.review_comments[0]["body"]) < 65_535


async def test_knows_comments_from_before_the_rename(
    forge: GitHubForge, github: FakeGitHub, pull_request: PullRequest
) -> None:
    first = await forge.comment(pull_request.ref, "one", sticky_key="preview")
    [comment] = github.issue_comments
    comment["body"] = comment["body"].replace("reviewbyrobot", "pr-reviewer")
    assert await forge.comment(pull_request.ref, "two", sticky_key="preview") == first
    assert [c["body"] for c in github.issue_comments] == [
        "<!-- reviewbyrobot:sticky=preview -->\ntwo"
    ]


async def test_sticky_comment_ignores_someone_elses_marker(
    forge: GitHubForge, github: FakeGitHub, pull_request: PullRequest
) -> None:
    await forge.comment(pull_request.ref, "one", sticky_key="preview")
    spoof = github.issue_comments.pop()
    github.issue_comments.append({**spoof, "id": 1, "user": {"login": "mallory"}})
    ref = await forge.comment(pull_request.ref, "two", sticky_key="preview")
    assert ref.id != "1"
    assert "one" in github.issue_comments[0]["body"]


async def test_resolve_pages_through_threads(
    forge: GitHubForge, github: FakeGitHub, pull_request: PullRequest
) -> None:
    findings = [finding(str(n), "app.py", 2) for n in range(5)]
    refs = await forge.post_review(pull_request, "s", findings)
    last = refs["4"]
    assert last.thread
    await forge.resolve_thread(last.thread)
    await forge.resolve_thread(last.thread)  # already resolved
    assert github.resolved == [f"T{last.id}"]
    with pytest.raises(PluginError, match="no review thread"):
        await forge.resolve_thread(ThreadRef(pr=pull_request.ref, id="12345"))


async def test_check_run_is_updated_then_restarted(
    forge: GitHubForge, github: FakeGitHub, pull_request: PullRequest
) -> None:
    for state in (CheckState.RUNNING, CheckState.SUCCESS):
        await forge.set_status(pull_request, CheckStatus(state=state, title="Reviewing"))
    assert len(github.check_runs) == 1
    assert github.check_runs[0]["conclusion"] == "success"
    await forge.set_status(pull_request, CheckStatus(state=CheckState.RUNNING, title="Again"))
    assert [r["status"] for r in github.check_runs] == ["in_progress", "completed"]


async def test_mergeability_waits_for_github(
    forge: GitHubForge, github: FakeGitHub, pull_request: PullRequest
) -> None:
    assert await forge.mergeability(pull_request.ref) is Mergeability.CONFLICTING
    github.mergeable = ["UNKNOWN"]
    assert await forge.mergeability(pull_request.ref) is Mergeability.UNKNOWN


async def test_permission(forge: GitHubForge) -> None:
    assert await forge.permission(REPO, "alice") is Permission.WRITE
    assert await forge.permission(REPO, "stranger") is Permission.NONE


async def test_lists_every_page_of_pull_requests(forge: GitHubForge) -> None:
    refs = await forge.list_open_pull_requests(REPO)
    assert [r.number for r in refs] == list(range(1, 151))


async def test_clone_token_is_limited_to_one_repo(forge: GitHubForge, github: FakeGitHub) -> None:
    credentials = await forge.clone_credentials(REPO)
    assert credentials.url == "https://github.com/acme/app.git"
    assert credentials.token == "ghs_test"
    assert github.token_requests[-1] == {
        "repositories": ["app"],
        "permissions": {"contents": "read"},
    }


async def test_forks_are_detected_and_not_pushed_to(
    forge: GitHubForge, github: FakeGitHub, pull_request: PullRequest
) -> None:
    assert not pull_request.is_fork
    for head_repo in ({"id": 2}, None):
        github.head_repo = head_repo
        fork = await forge.get_pull_request(pull_request.ref)
        assert fork.is_fork
        with pytest.raises(UnsupportedOperation):
            await forge.push(fork, [])


async def test_missing_installation_is_explained(forge: GitHubForge, github: FakeGitHub) -> None:
    github.installed = False
    with pytest.raises(PluginError, match="not installed on acme/app"):
        await forge.permission(REPO, "alice")


async def test_server_errors_retry_reads_but_never_writes(
    forge: GitHubForge, github: FakeGitHub, pull_request: PullRequest, monkeypatch
) -> None:
    async def instantly(*_args: object) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", instantly)
    monkeypatch.setattr("anyio.sleep", instantly)
    github.fail_next = [502]
    assert await forge.permission(REPO, "alice") is Permission.WRITE
    github.fail_next = [502]
    with pytest.raises(PluginError, match="502"):
        await forge.comment(PullRequestRef(repo=REPO, number=1), "once")
    assert len(github.calls("POST", "/issues/1/comments")) == 1
