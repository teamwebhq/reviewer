from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from fake_github import FakeGitHub
from pr_reviewer_github import GitHubForge
from pr_reviewer_github.setup import SIGN_IN_PATH

from pr_reviewer.plugins import PluginError, RedirectSetup
from pr_reviewer.plugins.interfaces import SignIn
from pr_reviewer.web.readers import CALLBACK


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
    assert manifest["callback_urls"] == ["https://reviewer.example.com/auth/callback"]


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


async def test_signing_in(github: FakeGitHub, private_key: str) -> None:
    app = {"app_id": "42", "private_key": private_key}
    client = {"client_id": "cid", "client_secret": "csecret"}
    assert GitHubForge(app).sign_in_label == "" and SIGN_IN_PATH == CALLBACK
    forge = GitHubForge({**app, **client}, transport=github.transport)
    assert isinstance(forge, SignIn) and forge.sign_in_label == "GitHub"
    back = "https://reviewer.example.com/auth/callback"
    url = urlsplit(
        forge.sign_in_url(callback_url=back, state="s t", code_challenge="c", choose_account=False)
    )
    assert (url.netloc, url.path) == ("github.com", "/login/oauth/authorize")
    query = parse_qs(url.query)
    assert query["redirect_uri"] == [back] and query["state"] == ["s t"]
    assert query["code_challenge_method"] == ["S256"] and "csecret" not in url.query
    assert await forge.finish_sign_in("good-code", callback_url=back, code_verifier="v") == "ann"
    [sent] = github.calls("POST", "/login/oauth/access_token")
    assert sent["code_verifier"] == "v" and sent["client_secret"] == "csecret"
    with pytest.raises(PluginError, match="bad_verification_code"):
        await forge.finish_sign_in("used", callback_url=back, code_verifier="v")
