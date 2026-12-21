from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from fake_github import FakeGitHub
from pr_reviewer_github import GitHubForge

from pr_reviewer.plugins import PluginError, RedirectSetup


def redirect(base_url: str, **values: str):
    forge = GitHubForge()
    assert isinstance(forge, RedirectSetup)
    callback = f"{base_url}/setup/forge/github-app/callback"
    target = forge.setup_redirect(
        "github-app", values, base_url=base_url, callback_url=callback, state="s t"
    )
    return target, json.loads(target.fields["manifest"])


def test_manifest_for_a_public_deployment() -> None:
    target, manifest = redirect("https://reviewer.example.com", organization="acme")
    assert urlsplit(target.url).path == "/organizations/acme/settings/apps/new"
    assert parse_qs(urlsplit(target.url).query) == {"state": ["s t"]}
    assert manifest["hook_attributes"]["url"] == "https://reviewer.example.com/webhooks/github"
    assert "push" in manifest["default_events"]
    assert manifest["public"] is False


@pytest.mark.parametrize("base", ["http://localhost:8000", "http://127.0.0.1", "http://10.0.0.1"])
def test_manifest_for_a_local_address_has_no_webhook(base: str) -> None:
    target, manifest = redirect(base)
    assert urlsplit(target.url).path == "/settings/apps/new"
    assert "hook_attributes" not in manifest and "default_events" not in manifest


async def test_code_becomes_credentials(github: FakeGitHub) -> None:
    forge = GitHubForge(transport=github.transport)
    result = await forge.finish_setup("github-app", {"code": "good-code"})
    assert result.options["app_id"] == "42"
    assert result.options["private_key"] == "PEM"
    assert result.next_url == "https://github.com/apps/test-reviewer/installations/new"
    with pytest.raises(PluginError, match="start again"):
        await forge.finish_setup("github-app", {"code": "used"})
    with pytest.raises(PluginError, match="valid code"):
        await forge.finish_setup("github-app", {"code": "../../user"})
