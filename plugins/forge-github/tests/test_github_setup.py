from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from fake_github import FakeGitHub
from reviewbyrobot_github import GitHubForge
from reviewbyrobot_github.setup import SIGN_IN_PATH, settings_url

from reviewbyrobot.plugins import PluginError, RedirectSetup
from reviewbyrobot.plugins.interfaces import SignIn
from reviewbyrobot.web.readers import CALLBACK


def redirect(base_url: str, **values: str):
    forge = GitHubForge()
    assert isinstance(forge, RedirectSetup)
    callback = f"{base_url}/setup/forge/github-app/callback"
    target = forge.setup_redirect(
        "github-app", values, base_url=base_url, callback_url=callback, state="s t"
    )
    return target, json.loads(target.fields["manifest"])


def test_manifest_for_a_public_deployment() -> None:
    target, manifest = redirect(
        "https://reviewer.example.com", organization="acme", name="K7-X4 Inspector"
    )
    assert manifest["name"] == "K7-X4 Inspector"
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
    assert 0 < len(manifest["name"]) <= 34


def test_says_where_the_logo_goes() -> None:
    app = {"slug": "k7-x4", "owner": {"login": "acme", "type": "Organization"}}
    url = "https://github.com/organizations/acme/settings/apps/k7-x4"
    assert settings_url("https://github.com", app) == url
    app["owner"] = {"login": "ann", "type": "User"}
    assert settings_url("https://github.com", app) == "https://github.com/settings/apps/k7-x4"
    options = {"app_id": "42", "private_key": "PEM", "slug": "k7-x4"}
    assert GitHubForge().setup_steps()[0].logo_url is None
    assert GitHubForge({**options, "settings_url": url}).setup_steps()[0].logo_url == url
    # An App from before the address was kept
    assert GitHubForge(options).setup_steps()[0].logo_url == "https://github.com/apps/k7-x4"


def test_says_where_to_install_it() -> None:
    options = {"app_id": "42", "private_key": "PEM", "slug": "k7-x4"}
    assert GitHubForge().setup_steps()[0].install_url is None
    kept = "https://ghe.example.com/github-apps/k7-x4/installations/new"
    assert GitHubForge({**options, "install_url": kept}).setup_steps()[0].install_url == kept
    # An App from before the address was kept
    step = GitHubForge(options).setup_steps()[0]
    assert step.install_url == "https://github.com/apps/k7-x4/installations/new"
    assert step.install_label == "Install it on GitHub"


async def test_code_becomes_credentials(github: FakeGitHub) -> None:
    forge = GitHubForge(transport=github.transport)
    result = await forge.finish_setup("github-app", {"code": "good-code"})
    assert result.options["app_id"] == "42"
    assert result.options["private_key"] == "PEM"
    assert result.next_url == "https://github.com/apps/test-reviewer/installations/new"
    assert result.options["install_url"] == result.next_url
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
