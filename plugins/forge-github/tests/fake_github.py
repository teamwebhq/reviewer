"""An in-memory GitHub API, strict about the rules that have bitten us."""

from __future__ import annotations

import itertools
import json
import re
from typing import Any
from urllib.parse import parse_qsl, unquote

import httpx
from reviewbyrobot_github.diff import commentable_lines

PATCH = "@@ -1,3 +1,4 @@\n one\n-two\n+TWO\n+two and a half\n three\n@@ -20,2 +21,2 @@\n x\n+y"
BOT = {"login": "test-reviewer[bot]", "id": 99, "type": "Bot"}


class FakeGitHub:
    def __init__(self) -> None:
        self.opened: list[Any] = []
        self.ids = itertools.count(1000)
        self.requests: list[tuple[str, str, Any]] = []
        self.files = [{"filename": "app.py", "patch": PATCH}, {"filename": "logo.png"}]
        self.head_sha = "a" * 40
        self.head_repo: dict[str, Any] | None = {"id": 1}
        self.review_comments: list[dict[str, Any]] = []
        self.issue_comments: list[dict[str, Any]] = []
        self.check_runs: list[dict[str, Any]] = []
        self.resolved: list[str] = []
        self.mergeable = ["UNKNOWN", "CONFLICTING"]
        self.permissions = {"alice": "write"}
        self.token_requests: list[dict[str, Any]] = []
        self.installed = True
        self.fail_next: list[int] = []
        self.reject_lines = False

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def calls(self, method: str, suffix: str) -> list[Any]:
        return [b for m, p, b in self.requests if m == method and p.endswith(suffix)]

    def sign_in(self, form: dict[str, str]) -> httpx.Response:
        self.requests.append(("POST", "/login/oauth/access_token", form))
        if form["code"] != "good-code":
            return httpx.Response(200, json={"error": "bad_verification_code"})
        return httpx.Response(200, json={"access_token": "ghu_ann", "token_type": "bearer"})

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login/oauth/access_token":
            return self.sign_in(dict(parse_qsl(request.content.decode())))
        if request.headers.get("Authorization") == "Bearer ghu_ann":
            assert request.url.path == "/user"
            return httpx.Response(200, json={"login": "ann"})
        body = json.loads(request.content) if request.content else None
        path = unquote(request.url.path)
        self.requests.append((request.method, path, body))
        if self.fail_next and "/access_tokens" not in path:
            return httpx.Response(self.fail_next.pop(0), json={"message": "injected"})
        status, data = self.route(request.method, path, dict(request.url.params), body)
        return httpx.Response(status, json=data)

    def route(self, method: str, path: str, params: dict[str, str], body: Any) -> tuple[int, Any]:
        def is_(m: str, pattern: str) -> re.Match[str] | None:
            return re.fullmatch(pattern, path) if m == method else None

        def page(items: list[Any]) -> list[Any]:
            size, number = int(params["per_page"]), int(params["page"])
            return items[(number - 1) * size : number * size]

        repo = "/repos/acme/app"
        if is_("GET", "/app"):
            return 200, {"slug": "test-reviewer"}
        if is_("GET", "/app/installations"):
            return 200, page([{"id": 7}, {"id": 8, "suspended_at": "2026-01-01T00:00:00Z"}])
        if is_("GET", "/installation/repositories"):
            owner = {"login": "acme"}
            names = ["app", *(f"repo-{n}" for n in range(120))]
            repos = [{"owner": owner, "name": n, "private": True, "archived": False} for n in names]
            repos.append({"owner": owner, "name": "old", "private": True, "archived": True})
            return 200, {"total_count": len(repos), "repositories": page(repos)}
        if is_("GET", f"{repo}/installation"):
            return (200, {"id": 7}) if self.installed else (404, {"message": "Not Found"})
        if is_("POST", "/app/installations/7/access_tokens"):
            self.token_requests.append(body or {})
            return 201, {
                "token": "ghs_test",
                "expires_at": "2099-01-01T00:00:00Z",
                "permissions": {},
            }
        if is_("GET", r"/users/test-reviewer\[bot\]"):
            return 200, BOT
        if is_("GET", f"{repo}/pulls/1"):
            return 200, {
                "title": "Add thing",
                "state": "open",
                "html_url": "https://github.example/pull",
                "body": None,
                "user": {"login": "alice"},
                "head": {"sha": self.head_sha, "ref": "feature", "repo": self.head_repo},
                "base": {"sha": "b" * 40, "ref": "main", "repo": {"id": 1}},
            }
        if is_("GET", repo):
            return 200, {"default_branch": "main"}
        if is_("GET", f"{repo}/branches/main"):
            return 200, {"commit": {"sha": self.head_sha}}
        if is_("POST", f"{repo}/pulls"):
            self.opened.append(body)
            return 201, {"number": 151}
        if is_("GET", f"{repo}/pulls"):
            return 200, page([{"number": n} for n in range(1, 151)])
        if is_("GET", f"{repo}/pulls/1/files"):
            return 200, page(self.files)
        if is_("POST", f"{repo}/pulls/1/reviews"):
            return self.review(body)
        if match := is_("GET", rf"{repo}/pulls/1/reviews/(\d+)/comments"):
            mine = [c for c in self.review_comments if c["review"] == int(match[1])]
            return 200, page(mine)
        if is_("GET", f"{repo}/pulls/1/comments"):
            return 200, page([{"user": BOT, **c} for c in self.review_comments])
        if match := is_("POST", rf"{repo}/pulls/comments/(\d+)/reactions"):
            assert body == {"content": "eyes"}
            known = int(match[1]) in {c["id"] for c in self.review_comments}
            return (201, {"id": 1}) if known else (404, {"message": "Not Found"})
        if is_("POST", f"{repo}/pulls/1/comments"):
            assert body["subject_type"] == "file"
            if body["path"] not in {f["filename"] for f in self.files}:
                return 422, {"message": "path could not be resolved"}
            return 201, self.add(self.review_comments, {"review": 0, **body})
        if match := is_("POST", rf"{repo}/pulls/1/comments/(\d+)/replies"):
            root = next((c for c in self.review_comments if c["id"] == int(match[1])), None)
            if root is None or "in_reply_to_id" in root:
                return 404, {"message": "Not Found"}
            reply = {"review": 0, "in_reply_to_id": root["id"], **body}
            return 201, self.add(self.review_comments, reply)
        if is_("GET", f"{repo}/issues/1/comments"):
            return 200, page(self.issue_comments)
        if is_("POST", f"{repo}/issues/1/comments"):
            return 201, self.add(self.issue_comments, {"user": BOT, **body})
        if match := is_("PATCH", rf"{repo}/issues/comments/(\d+)"):
            comment = next(c for c in self.issue_comments if c["id"] == int(match[1]))
            comment |= body
            return 200, comment
        if match := is_("GET", rf"{repo}/collaborators/(.+)/permission"):
            if match[1] in self.permissions:
                return 200, {"permission": self.permissions[match[1]]}
            return 404, {"message": "Not Found"}
        if is_("GET", rf"{repo}/commits/\w+/check-runs"):
            return 200, {"total_count": len(self.check_runs), "check_runs": self.check_runs[:1]}
        if is_("POST", f"{repo}/check-runs"):
            run = {"id": next(self.ids), **body}
            self.check_runs.insert(0, run)
            return 201, run
        if match := is_("PATCH", rf"{repo}/check-runs/(\d+)"):
            run = next(r for r in self.check_runs if r["id"] == int(match[1]))
            run |= body
            return 200, run
        if is_("POST", "/graphql"):
            return 200, {"data": self.graphql(body["query"], body["variables"])}
        if is_("POST", "/app-manifests/good-code/conversions"):
            return 201, {
                "id": 42,
                "slug": "test-reviewer",
                "name": "Test Reviewer",
                "pem": "PEM",
                "webhook_secret": "hush",
                "client_id": "cid",
                "client_secret": "csecret",
                "html_url": "https://github.com/apps/test-reviewer",
            }
        return 404, {"message": f"Not Found: {method} {path}"}

    def add(self, items: list[dict[str, Any]], item: dict[str, Any]) -> dict[str, Any]:
        item = {"id": next(self.ids), **item}
        items.append(item)
        return item

    def review(self, body: dict[str, Any]) -> tuple[int, Any]:
        assert body["event"] == "COMMENT"
        if not body["body"]:
            return 422, {"message": "body is required"}
        lines = {f["filename"]: commentable_lines(f.get("patch", "")) for f in self.files}
        for c in body["comments"]:
            valid = lines.get(c["path"], {})
            if c["line"] not in valid or c.get("start_line", c["line"]) not in valid:
                return 422, {"message": "Line could not be resolved"}
        if body["comments"] and self.reject_lines:
            return 422, {"message": "Line could not be resolved"}
        review_id = next(self.ids)
        for c in body["comments"]:
            self.add(self.review_comments, {"review": review_id, **c})
        return 200, {"id": review_id}

    def graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        if "mergeable" in query:
            state = self.mergeable.pop(0) if len(self.mergeable) > 1 else self.mergeable[0]
            return {"repository": {"pullRequest": {"mergeable": state}}}
        if "resolveReviewThread" in query:
            self.resolved.append(variables["id"])
            return {"resolveReviewThread": {"thread": {"id": variables["id"]}}}
        roots = [c for c in self.review_comments if "in_reply_to_id" not in c]
        start = int(variables["after"] or 0)
        end = start + 2  # small pages, to exercise paging
        threads = {
            "nodes": [
                {
                    "id": f"T{c['id']}",
                    "isResolved": f"T{c['id']}" in self.resolved,
                    "comments": {"nodes": [{"databaseId": c["id"]}]},
                }
                for c in roots[start:end]
            ],
            "pageInfo": {"hasNextPage": end < len(roots), "endCursor": str(end)},
        }
        return {"repository": {"pullRequest": {"reviewThreads": threads}}}
