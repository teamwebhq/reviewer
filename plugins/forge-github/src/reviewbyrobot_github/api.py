"""A thin GitHub App client: raw REST and GraphQL calls, with errors as plugin errors."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from urllib.parse import quote

import httpx
from githubkit import GitHub
from githubkit.auth import AppAuthStrategy
from githubkit.cache import MemCacheStrategy
from githubkit.exception import (
    GitHubException,
    GraphQLFailed,
    RateLimitExceeded,
    RequestFailed,
)
from githubkit.retry import RetryOption

from reviewbyrobot.domain import RepoRef
from reviewbyrobot.plugins import PluginError

PAGE_SIZE = 100
MAX_RATE_LIMIT_WAIT = timedelta(minutes=2)


class ApiError(PluginError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def should_retry(exc: GitHubException, attempt: int) -> RetryOption:
    if isinstance(exc, RateLimitExceeded):
        # GitHub refused the request, so nothing was written and any method may retry.
        return RetryOption(attempt < 1 and exc.retry_after <= MAX_RATE_LIMIT_WAIT, exc.retry_after)
    if isinstance(exc, RequestFailed) and exc.response.status_code >= 500:
        # A failed write may still have happened. Retrying it could post a comment twice.
        safe = exc.request.method == "GET"
        return RetryOption(safe and attempt < 3, timedelta(seconds=(attempt + 1) ** 2))
    return RetryOption(False)


def repo_path(repo: RepoRef) -> str:
    return f"/repos/{quote(repo.owner, safe='')}/{quote(repo.name, safe='')}"


def _describe(exc: GitHubException) -> str:
    if isinstance(exc, GraphQLFailed):
        return "; ".join(e.message for e in exc.response.errors or []) or "GraphQL error"
    if isinstance(exc, RequestFailed):
        detail = ""
        try:
            data = exc.response.json()
            detail = str(data.get("message", ""))
            if data.get("errors"):
                detail += f" {data['errors']}"
        except ValueError, AttributeError:
            pass
        request = exc.request
        return f"{request.method} {request.url.path}: {exc.response.status_code} {detail}".strip()
    return f"{type(exc).__name__}: {exc}"


class GitHubApi:
    def __init__(
        self,
        app_id: str,
        private_key: str,
        *,
        api_url: str = "https://api.github.com",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._auth = AppAuthStrategy(app_id, private_key)
        self._app = GitHub(
            self._auth,
            base_url=api_url,
            user_agent="reviewbyrobot",
            cache_strategy=MemCacheStrategy(),
            # GitHub allows caching GETs for 60 s, which would hide a push made since.
            http_cache=False,
            auto_retry=should_retry,
            timeout=30,
            async_transport=transport,
        )
        self._installations: dict[tuple[str, str], int] = {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}

    @staticmethod
    def _key(repo: RepoRef) -> tuple[str, str]:
        return repo.owner.lower(), repo.name.lower()

    def remember_installation(self, repo: RepoRef, installation_id: int) -> None:
        self._installations[self._key(repo)] = installation_id

    async def installation_id(self, repo: RepoRef) -> int:
        key = self._key(repo)
        async with self._locks.setdefault(key, asyncio.Lock()):
            if key not in self._installations:
                try:
                    found = await self.app("GET", f"{repo_path(repo)}/installation")
                except ApiError as exc:
                    if exc.status == 404:
                        # Not an ApiError: callers read a 404 as "no such user" and the like.
                        raise PluginError(
                            f"the GitHub App is not installed on {repo.full_name}"
                        ) from exc
                    raise
                self._installations[key] = found["id"]
            return self._installations[key]

    async def app(self, method: str, path: str, **kwargs: Any) -> Any:
        """Call the API as the App itself, rather than as one of its installations."""
        return await self._call(self._app, method, path, **kwargs)

    async def repo(self, repo: RepoRef, method: str, path: str, **kwargs: Any) -> Any:
        """Call the API as the App's installation on a repo. `path` is relative to the repo."""
        client = await self._client(repo)
        try:
            return await self._call(client, method, repo_path(repo) + path, **kwargs)
        except ApiError as exc:
            if exc.status in (401, 403, 404):
                # The App may have been reinstalled, which gives it a new installation id.
                self._installations.pop(self._key(repo), None)
            raise

    async def user(self, repo: RepoRef, login: str) -> Any:
        return await self._call(await self._client(repo), "GET", f"/users/{quote(login, safe='')}")

    async def installed_repos(self, forge: str) -> AsyncIterator[dict[str, Any]]:
        """Every repository of every account that the App is installed on."""

        async def items(client: GitHub[Any], path: str, key: str | None) -> list[dict[str, Any]]:
            found: list[dict[str, Any]] = []
            while True:
                page = len(found) // PAGE_SIZE + 1
                params = {"per_page": PAGE_SIZE, "page": page}
                data = await self._call(client, "GET", path, params=params)
                batch = data[key] if key else data
                found += batch
                if len(batch) < PAGE_SIZE:
                    return found

        for installation in await items(self._app, "/app/installations", None):
            if installation.get("suspended_at"):
                continue
            client = self._app.with_auth(self._auth.as_installation(installation["id"]))
            for repo in await items(client, "/installation/repositories", "repositories"):
                ref = RepoRef(forge=forge, owner=repo["owner"]["login"], name=repo["name"])
                self.remember_installation(ref, installation["id"])
                yield repo

    async def pages(
        self, repo: RepoRef, path: str, *, key: str | None = None, **params: Any
    ) -> AsyncIterator[dict[str, Any]]:
        """Every item of a list endpoint. `key` names the list if the response wraps it."""
        page = 1
        while True:
            data = await self.repo(
                repo, "GET", path, params={**params, "per_page": PAGE_SIZE, "page": page}
            )
            items = data[key] if key else data
            for item in items:
                yield item
            if len(items) < PAGE_SIZE:
                return
            page += 1

    async def graphql(self, repo: RepoRef, query: str, **variables: Any) -> dict[str, Any]:
        client = await self._client(repo)
        try:
            return await client.async_graphql(query, variables)
        except GitHubException as exc:
            raise ApiError(f"GitHub: {_describe(exc)}") from exc

    async def _client(self, repo: RepoRef) -> GitHub[Any]:
        installation = await self.installation_id(repo)
        return self._app.with_auth(self._auth.as_installation(installation))

    @staticmethod
    async def _call(client: GitHub[Any], method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = await client.arequest(method, path, **kwargs)
        except GitHubException as exc:
            status = exc.response.status_code if isinstance(exc, RequestFailed) else None
            raise ApiError(f"GitHub: {_describe(exc)}", status) from exc
        return response.json() if response.content else None
