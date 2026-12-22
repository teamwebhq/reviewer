from __future__ import annotations

import pytest

from reviewbyrobot.domain import Finding, PullRequest
from reviewbyrobot.plugins import Capability, Forge, WebhookRejected


def finding(n: int) -> Finding:
    return Finding(
        id=f"f{n}",
        file="app.py",
        line=n,
        severity=50,
        confidence=80,
        category="bug",
        title=f"Finding {n}",
        body=f"Body {n}",
    )


class ForgeConformance:
    """Requires a `forge` fixture and a `pull_request` fixture: an open PR the suite may
    comment on (for a real forge, a PR in a throwaway test repository)."""

    async def test_implements_interface(self, forge: Forge) -> None:
        assert isinstance(forge, Forge)
        assert isinstance(forge.capabilities, frozenset)

    async def test_rejects_unsigned_webhooks(self, forge: Forge) -> None:
        with pytest.raises(WebhookRejected):
            await forge.parse_webhook({}, b'{"not": "signed"}')

    async def test_review_returns_a_comment_per_finding(
        self, forge: Forge, pull_request: PullRequest
    ) -> None:
        findings = [finding(1), finding(2)]
        refs = await forge.post_review(pull_request, "summary", findings)
        assert set(refs) == {"f1", "f2"}
        if Capability.THREAD_RESOLVE in forge.capabilities:
            assert all(ref.thread is not None for ref in refs.values())

    async def test_reply_stays_in_thread(self, forge: Forge, pull_request: PullRequest) -> None:
        refs = await forge.post_review(pull_request, "summary", [finding(3)])
        original = refs["f3"]
        reply = await forge.reply(original, "thanks")
        assert reply.pr == pull_request.ref
        assert reply.thread == original.thread
        await forge.acknowledge(reply)
        if original.thread:
            first, second = await forge.get_thread(original.thread)
            assert "Body 3" in first.body and second.body == "thanks"
            assert first.by_self and second.by_self
        if Capability.THREAD_RESOLVE in forge.capabilities and original.thread:
            await forge.resolve_thread(original.thread)

    async def test_sticky_comments_are_edited_in_place(
        self, forge: Forge, pull_request: PullRequest
    ) -> None:
        first = await forge.comment(pull_request.ref, "one", sticky_key="conformance")
        second = await forge.comment(pull_request.ref, "two", sticky_key="conformance")
        other = await forge.comment(pull_request.ref, "three")
        assert second == first
        assert other != first

    async def test_lists_the_repository(self, forge: Forge, pull_request: PullRequest) -> None:
        assert pull_request.ref.repo in [repo.ref for repo in await forge.list_repos()]

    async def test_get_pull_request_round_trips(
        self, forge: Forge, pull_request: PullRequest
    ) -> None:
        fetched = await forge.get_pull_request(pull_request.ref)
        assert fetched.ref == pull_request.ref
        assert fetched.head_sha == pull_request.head_sha
