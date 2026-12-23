"""The Forge interface, implemented as a GitHub App."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from reviewbyrobot.domain import (
    BranchTip,
    CheckState,
    CheckStatus,
    CloneCredentials,
    CommentRef,
    CommitRef,
    Finding,
    Merge,
    Mergeability,
    Patch,
    Permission,
    PullRequest,
    PullRequestRef,
    RepoInfo,
    RepoRef,
    SetupRedirect,
    SetupResult,
    SetupStep,
    ThreadComment,
    ThreadRef,
)
from reviewbyrobot.events import ForgeEvent
from reviewbyrobot.plugins import Capability, PluginError, UnsupportedOperation, WebhookRejected
from reviewbyrobot_github import oauth, setup, webhooks
from reviewbyrobot_github.api import ApiError, GitHubApi
from reviewbyrobot_github.diff import commentable_lines
from reviewbyrobot_github.git import Identity, push_merge, push_patches

log = logging.getLogger(__name__)
MAX_BODY = 65_000  # GitHub's limit is 65,535 characters
MERGEABILITY_WAITS_S = (1, 2, 4, 8)  # GitHub computes it in the background, once asked

_MERGEABLE = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) { mergeable } }
}"""

_THREADS = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $after) {
        nodes { id isResolved comments(first: 1) { nodes { databaseId } } }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}"""

_RESOLVE = """
mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { id } } }"""

_CHECK_STATES: dict[CheckState, dict[str, str]] = {
    CheckState.PENDING: {"status": "queued"},
    CheckState.RUNNING: {"status": "in_progress"},
    CheckState.SUCCESS: {"status": "completed", "conclusion": "success"},
    CheckState.NEUTRAL: {"status": "completed", "conclusion": "neutral"},
    CheckState.FAILURE: {"status": "completed", "conclusion": "failure"},
}


OLD_NAME = "pr-reviewer"  # in the tags of comments from before the project was renamed
ANY_MARKER = re.compile(rf"\A<!-- (?:reviewbyrobot|{OLD_NAME}):.*? -->\n")


def marker(kind: str, value: str) -> str:
    """A hidden tag that lets us find our own comments again."""
    return f"<!-- reviewbyrobot:{kind}={quote(value, safe='')} -->"


def with_marker(body: str, tag: str) -> str:
    # The tag goes first, so that shortening a long body can't cut it off.
    return clip(f"{tag}\n{body}")


def clip(body: str) -> str:
    return body if len(body) <= MAX_BODY else f"{body[:MAX_BODY]}\n\n… (shortened)"


def finding_body(finding: Finding, note: str = "") -> str:
    parts = [f"**{finding.title}**", finding.body]
    if finding.proposed_fix:
        parts.append(f"**Suggested fix:** {finding.proposed_fix}")
    if finding.next_step:
        parts.append(finding.next_step)
    parts.append(
        f"<sub>{finding.category} · severity {finding.severity} · "
        f"confidence {finding.confidence}</sub>"
    )
    if note:
        parts.insert(0, note)
    return with_marker("\n\n".join(parts), marker("finding", finding.id))


class GitHubForge:
    name = "github"
    capabilities = frozenset(
        {Capability.THREAD_RESOLVE, Capability.CHECKS, Capability.INLINE_REVIEW}
    )

    def __init__(
        self,
        options: Mapping[str, str] | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        options = options or {}
        self._transport = transport
        # For GitHub Enterprise Server: url=https://git.example.com
        self._web_url = options.get("url", "https://github.com").rstrip("/")
        on_github_com = self._web_url == "https://github.com"
        self._api_url = "https://api.github.com" if on_github_com else f"{self._web_url}/api/v3"
        self._check_name = options.get("check_name") or "Review By Robot"
        self._webhook_secret = options.get("webhook_secret", "")
        self._app_id = options.get("app_id", "")
        self._slug = options.get("slug", "")
        self._settings_url = options.get("settings_url", "")
        self._install_url = options.get("install_url", "")
        self._client_id = options.get("client_id", "")
        self._client_secret = options.get("client_secret", "")
        # Env vars often carry a key's line breaks as a literal \n.
        key = options.get("private_key", "").replace("\\n", "\n")
        self._client = (
            GitHubApi(self._app_id, key, api_url=self._api_url, transport=transport)
            if self._app_id and key
            else None
        )
        self._identity: Identity | None = None

    # --- Setup ---------------------------------------------------------------------------

    def setup_steps(self) -> list[SetupStep]:
        current = f"GitHub App {self._slug}" if self._client and self._slug else ""
        # Apps from before `settings_url` was kept: their public page.
        logo_url = self._settings_url or f"{self._web_url}/apps/{self._slug}"
        # And from before `install_url` was: github.com's address for it.
        install_url = self._install_url or f"{self._web_url}/apps/{self._slug}/installations/new"
        if not current:
            return [setup.step(current, None)]
        return [setup.step(current, logo_url, install_url)]

    def setup_redirect(
        self,
        step_id: str,
        values: Mapping[str, str],
        *,
        base_url: str,
        callback_url: str,
        state: str,
    ) -> SetupRedirect:
        return setup.redirect(self._web_url, values, base_url, callback_url, state)

    async def finish_setup(self, step_id: str, params: Mapping[str, str]) -> SetupResult:
        return await setup.convert(
            self._api_url, self._web_url, params.get("code", ""), self._transport
        )

    async def aclose(self) -> None:
        return None

    # --- Signing in ----------------------------------------------------------------------

    @property
    def sign_in_label(self) -> str:
        return "GitHub" if self._client and self._client_id and self._client_secret else ""

    @property
    def sign_in_icon(self) -> str:
        return oauth.LOGO

    def sign_in_url(
        self, *, callback_url: str, state: str, code_challenge: str, choose_account: bool
    ) -> str:
        query = {
            "client_id": self._client_id,
            "redirect_uri": callback_url,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "allow_signup": "false",
        }
        if choose_account:
            query["prompt"] = "select_account"
        return f"{self._web_url}/login/oauth/authorize?{urlencode(query)}"

    async def finish_sign_in(self, code: str, *, callback_url: str, code_verifier: str) -> str:
        form = {
            "client_id": self._client_id,
            "client_secret": self._client_secret,
            "code": code,
            "redirect_uri": callback_url,
            "code_verifier": code_verifier,
        }
        return await oauth.account(self._web_url, self._api_url, form, self._transport)

    @property
    def _api(self) -> GitHubApi:
        if self._client is None:
            raise PluginError("the GitHub App is not set up yet: open /setup")
        return self._client

    async def _login(self) -> str:
        """The App's own account name."""
        if not self._slug:
            self._slug = (await self._api.app("GET", "/app"))["slug"]
        return f"{self._slug}[bot]"

    # --- Webhooks ------------------------------------------------------------------------

    async def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> list[ForgeEvent]:
        lower = {k.lower(): v for k, v in headers.items()}
        if not self._webhook_secret:
            raise WebhookRejected("no webhook secret is configured")
        signature = lower.get("x-hub-signature-256", "")
        if not webhooks.valid_signature(self._webhook_secret, body, signature):
            raise WebhookRejected("bad signature")
        event, delivery = lower.get("x-github-event"), lower.get("x-github-delivery")
        if not event or not delivery:
            raise WebhookRejected("missing GitHub event headers")
        try:
            payload = json.loads(body)
            if "installation" in payload and "repository" in payload and self._client:
                self._client.remember_installation(
                    webhooks.repo_ref(payload), payload["installation"]["id"]
                )
            by_self = (
                "sender" in payload
                and webhooks.is_bot(payload)
                and payload["sender"]["login"] == await self._login()
            )
            return webhooks.translate(event, delivery, payload, by_self=by_self)
        except (ValueError, KeyError, TypeError) as exc:
            raise WebhookRejected(f"unexpected {event} payload: {exc!r}") from exc

    # --- Reading -------------------------------------------------------------------------

    async def list_repos(self) -> list[RepoInfo]:
        return [
            RepoInfo(
                ref=RepoRef(forge=self.name, owner=repo["owner"]["login"], name=repo["name"]),
                private=repo["private"],
            )
            async for repo in self._api.installed_repos(self.name)
            if not repo["archived"]
        ]

    async def _token(self, repo: RepoRef, access: str) -> dict[str, Any]:
        """A one-hour token for the contents of a single repository."""
        installation = await self._api.installation_id(repo)
        return await self._api.app(
            "POST",
            f"/app/installations/{installation}/access_tokens",
            json={"repositories": [repo.name], "permissions": {"contents": access}},
        )

    def _git_url(self, repo: RepoRef) -> str:
        return f"{self._web_url}/{repo.full_name}.git"

    async def clone_credentials(self, repo: RepoRef, *, write: bool = False) -> CloneCredentials:
        token = await self._token(repo, "write" if write else "read")
        return CloneCredentials(
            url=self._git_url(repo),
            username="x-access-token",
            token=token["token"],
            expires_at=token["expires_at"],
            write=write,
        )

    async def get_pull_request(self, ref: PullRequestRef) -> PullRequest:
        pr = await self._api.repo(ref.repo, "GET", f"/pulls/{ref.number}")
        head_repo = pr["head"]["repo"]  # null once a fork has been deleted
        return PullRequest(
            ref=ref,
            title=pr["title"],
            body=pr["body"] or "",
            author=pr["user"]["login"],
            head_sha=pr["head"]["sha"],
            head_branch=pr["head"]["ref"],
            base_sha=pr["base"]["sha"],
            base_branch=pr["base"]["ref"],
            is_draft=pr.get("draft", False),
            is_open=pr["state"] == "open",
            url=pr["html_url"],
            is_fork=head_repo is None or head_repo["id"] != pr["base"]["repo"]["id"],
        )

    async def list_open_pull_requests(
        self, repo: RepoRef, *, base_branch: str | None = None
    ) -> list[PullRequestRef]:
        params = {"base": base_branch} if base_branch else {}
        return [
            PullRequestRef(repo=repo, number=pr["number"])
            async for pr in self._api.pages(repo, "/pulls", state="open", **params)
        ]

    async def mergeability(self, pr: PullRequestRef) -> Mergeability:
        for wait in (*MERGEABILITY_WAITS_S, None):
            data = await self._api.graphql(
                pr.repo, _MERGEABLE, owner=pr.repo.owner, name=pr.repo.name, number=pr.number
            )
            result = Mergeability(data["repository"]["pullRequest"]["mergeable"].lower())
            if result is not Mergeability.UNKNOWN or wait is None:
                return result
            await asyncio.sleep(wait)
        raise AssertionError("unreachable")

    async def permission(self, repo: RepoRef, user: str) -> Permission:
        try:
            data = await self._api.repo(
                repo, "GET", f"/collaborators/{quote(user, safe='')}/permission"
            )
        except ApiError as exc:
            if exc.status == 404:
                return Permission.NONE
            raise
        return Permission(data["permission"])

    # --- Reviews and comments ------------------------------------------------------------

    async def post_review(
        self, pr: PullRequest, summary: str, findings: list[Finding]
    ) -> dict[str, CommentRef]:
        changed = {
            f["filename"]: commentable_lines(f.get("patch") or "")
            async for f in self._api.pages(pr.ref.repo, f"/pulls/{pr.ref.number}/files")
        }
        inline: list[Finding] = []
        elsewhere: list[Finding] = []
        for f in findings:
            (inline if f.line in changed.get(f.file, {}) else elsewhere).append(f)

        try:
            review = await self._create_review(pr, summary, inline, changed)
        except ApiError as exc:
            if exc.status != 422 or not inline:
                raise
            # GitHub rejects a whole review over one line it doesn't accept, for instance when
            # the branch was pushed to in the meantime. Post those findings on their files.
            elsewhere, inline = [*inline, *elsewhere], []
            review = await self._create_review(pr, summary, [], changed)

        refs: dict[str, CommentRef] = {}
        if inline:
            tags = {marker("finding", f.id): f.id for f in inline}
            path = f"/pulls/{pr.ref.number}/reviews/{review['id']}/comments"
            async for comment in self._api.pages(pr.ref.repo, path):
                if (finding_id := tags.get(comment["body"].split("\n", 1)[0])) is not None:
                    refs[finding_id] = self._thread_comment(pr.ref, comment["id"])
        for f in elsewhere:
            refs[f.id] = await self._comment_outside_diff(pr, f, in_diff=f.file in changed)
        return refs

    async def _create_review(
        self,
        pr: PullRequest,
        summary: str,
        inline: list[Finding],
        changed: dict[str, dict[int, int]],
    ) -> dict[str, Any]:
        comments = []
        for f in inline:
            comment = {"path": f.file, "line": f.line, "side": "RIGHT", "body": finding_body(f)}
            hunks = changed[f.file]
            if f.end_line and f.end_line > f.line and hunks.get(f.end_line) == hunks[f.line]:
                comment |= {"start_line": f.line, "start_side": "RIGHT", "line": f.end_line}
            comments.append(comment)
        return await self._api.repo(
            pr.ref.repo,
            "POST",
            f"/pulls/{pr.ref.number}/reviews",
            json={
                "commit_id": pr.head_sha,
                "event": "COMMENT",
                "body": clip(summary) or "Review finished.",
                "comments": comments,
            },
        )

    async def _comment_outside_diff(
        self, pr: PullRequest, f: Finding, *, in_diff: bool
    ) -> CommentRef:
        body = finding_body(f, f"`{f.file}`, line {f.line}:")
        if in_diff:
            try:
                comment = await self._api.repo(
                    pr.ref.repo,
                    "POST",
                    f"/pulls/{pr.ref.number}/comments",
                    json={
                        "commit_id": pr.head_sha,
                        "path": f.file,
                        "subject_type": "file",
                        "body": body,
                    },
                )
                return self._thread_comment(pr.ref, comment["id"])
            except ApiError as exc:
                if exc.status != 422:
                    raise
        return await self.comment(pr.ref, body)

    @staticmethod
    def _thread_comment(pr: PullRequestRef, comment_id: int) -> CommentRef:
        # A thread is known by its first comment. That is what webhooks and the reply endpoint
        # use; only resolving needs GraphQL's own thread id, and looks it up.
        return CommentRef(pr=pr, id=str(comment_id), thread=ThreadRef(pr=pr, id=str(comment_id)))

    async def get_thread(self, thread: ThreadRef) -> list[ThreadComment]:
        login = await self._login()
        comments = []
        async for comment in self._api.pages(thread.pr.repo, f"/pulls/{thread.pr.number}/comments"):
            if thread.id in (str(comment["id"]), str(comment.get("in_reply_to_id"))):
                author = (comment.get("user") or {}).get("login", "ghost")  # a deleted account
                body = ANY_MARKER.sub("", comment["body"])
                comments.append(ThreadComment(author=author, body=body, by_self=author == login))
        if not comments:
            raise PluginError(f"no review thread {thread.id} on {thread.pr.repo.full_name}")
        return comments

    async def acknowledge(self, comment: CommentRef) -> None:
        kind = "pulls" if comment.thread else "issues"
        path = f"/{kind}/comments/{comment.id}/reactions"
        try:
            await self._api.repo(comment.pr.repo, "POST", path, json={"content": "eyes"})
        except PluginError as exc:
            log.info("could not react to a comment: %s", exc)

    async def reply(self, to: CommentRef, body: str) -> CommentRef:
        if to.thread is None:
            return await self.comment(to.pr, body)
        comment = await self._api.repo(
            to.pr.repo,
            "POST",
            f"/pulls/{to.pr.number}/comments/{to.thread.id}/replies",
            json={"body": clip(body)},
        )
        return CommentRef(pr=to.pr, id=str(comment["id"]), thread=to.thread)

    async def comment(
        self, pr: PullRequestRef, body: str, *, sticky_key: str | None = None
    ) -> CommentRef:
        path = f"/issues/{pr.number}/comments"
        if sticky_key is None:
            comment = await self._api.repo(pr.repo, "POST", path, json={"body": clip(body)})
            return CommentRef(pr=pr, id=str(comment["id"]))

        tag = marker("sticky", sticky_key)
        old_tag = tag.replace("reviewbyrobot", OLD_NAME, 1)
        payload = {"body": with_marker(body, tag)}
        login = await self._login()
        async for existing in self._api.pages(pr.repo, path):
            # Anyone can write the tag, but only our own comments are ours to edit.
            own = (existing.get("user") or {}).get("login") == login
            if own and (existing["body"] or "").startswith((tag, old_tag)):
                await self._api.repo(
                    pr.repo, "PATCH", f"/issues/comments/{existing['id']}", json=payload
                )
                return CommentRef(pr=pr, id=str(existing["id"]))
        comment = await self._api.repo(pr.repo, "POST", path, json=payload)
        return CommentRef(pr=pr, id=str(comment["id"]))

    async def resolve_thread(self, thread: ThreadRef) -> None:
        repo, after = thread.pr.repo, None
        while True:
            data = await self._api.graphql(
                repo,
                _THREADS,
                owner=repo.owner,
                name=repo.name,
                number=thread.pr.number,
                after=after,
            )
            threads = data["repository"]["pullRequest"]["reviewThreads"]
            for node in threads["nodes"]:
                first = node["comments"]["nodes"]
                if first and str(first[0]["databaseId"]) == thread.id:
                    if not node["isResolved"]:
                        await self._api.graphql(repo, _RESOLVE, id=node["id"])
                    return
            if not threads["pageInfo"]["hasNextPage"]:
                raise PluginError(f"no review thread {thread.id} on {repo.full_name}")
            after = threads["pageInfo"]["endCursor"]

    async def set_status(self, pr: PullRequest, status: CheckStatus) -> None:
        repo = pr.ref.repo
        payload: dict[str, Any] = {
            "name": self._check_name,
            **_CHECK_STATES[status.state],
            "output": {"title": status.title, "summary": clip(status.summary) or status.title},
        }
        if status.details_url:
            payload["details_url"] = status.details_url
        found = await self._api.repo(
            repo,
            "GET",
            f"/commits/{pr.head_sha}/check-runs",
            params={
                "check_name": self._check_name,
                "app_id": self._app_id,
                "filter": "latest",
            },
        )
        latest = found["check_runs"][0] if found["check_runs"] else None
        # A finished run stays as it was; starting over gets a new one.
        reopening = latest and latest["status"] == "completed" and "conclusion" not in payload
        if latest and not reopening:
            await self._api.repo(repo, "PATCH", f"/check-runs/{latest['id']}", json=payload)
        else:
            payload["head_sha"] = pr.head_sha
            await self._api.repo(repo, "POST", "/check-runs", json=payload)

    # --- Writing code --------------------------------------------------------------------

    async def _author(self, repo: RepoRef) -> Identity:
        """The App's bot user, in the form GitHub links commits to."""
        if self._identity is None:
            login = await self._login()
            user = await self._api.user(repo, login)
            host = "users.noreply.github.com"
            if self._web_url != "https://github.com":
                host = f"users.noreply.{self._web_url.split('://', 1)[-1]}"
            self._identity = Identity(login, f"{user['id']}+{login}@{host}")
        return self._identity

    async def _push_arguments(self, pr: PullRequest) -> dict[str, Any]:
        repo = pr.ref.repo
        if pr.is_fork:
            raise UnsupportedOperation(
                f"{repo.full_name}#{pr.ref.number} comes from a fork, which a GitHub App "
                "can't push to"
            )
        return await self._push_to(BranchTip(repo=repo, name=pr.head_branch, sha=pr.head_sha))

    async def _push_to(self, tip: BranchTip) -> dict[str, Any]:
        return {
            "url": self._git_url(tip.repo),
            "token": (await self._token(tip.repo, "write"))["token"],
            "branch": tip.name,
            "expected_head": tip.sha,
            "author": await self._author(tip.repo),
        }

    async def default_branch(self, repo: RepoRef) -> BranchTip:
        name = (await self._api.repo(repo, "GET", ""))["default_branch"]
        branch = await self._api.repo(repo, "GET", f"/branches/{quote(name)}")
        return BranchTip(repo=repo, name=name, sha=branch["commit"]["sha"])

    async def propose(
        self, base: BranchTip, *, branch: str, patch: Patch, title: str, body: str
    ) -> PullRequestRef:
        await push_patches(**await self._push_to(base), patches=[patch], new_branch=branch)
        opened = await self._api.repo(
            base.repo,
            "POST",
            "/pulls",
            json={"title": title, "head": branch, "base": base.name, "body": clip(body)},
        )
        return PullRequestRef(repo=base.repo, number=opened["number"])

    async def push(self, pr: PullRequest, patches: list[Patch]) -> list[CommitRef]:
        shas = await push_patches(**await self._push_arguments(pr), patches=patches)
        return [CommitRef(repo=pr.ref.repo, sha=sha) for sha in shas]

    async def push_merge(self, pr: PullRequest, merge: Merge) -> CommitRef:
        sha = await push_merge(**await self._push_arguments(pr), merge=merge)
        return CommitRef(repo=pr.ref.repo, sha=sha)
