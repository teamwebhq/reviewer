---
title: Contributing
description: Run the reviewer on your computer, run its tests, and find your way around the code.
weight: 7
---

PR Reviewer is open source under the MIT license, on [GitHub](https://github.com/teamwebhq/reviewer). The [design plan](https://github.com/teamwebhq/reviewer/blob/main/docs/PLAN.md) has the reasoning behind the architecture.

## Set up

You need Python 3.14, [uv](https://docs.astral.sh/uv/) and Node.js 22 or newer.

```sh
git clone https://github.com/teamwebhq/reviewer.git
cd reviewer
uv sync
(cd plugins/sandbox-railway && npm install && npm run build)
uv run pytest
```

## Run it

```sh
export ENCRYPTION_KEY=$(openssl rand -hex 32)   # keep it, or saved settings can't be read
FORGE=github SANDBOX=railway AGENT=claude uv run pr-reviewer
```

Open the sign-in link from the log, and connect your accounts.

## Get webhooks on your computer

GitHub can't reach `localhost`, so an App that you create from there has no webhook. You can still [have a pull request reviewed by hand](#review-a-pull-request-by-hand). To have the reviewer notice pull requests, comments and commands by itself, give it a public address with a tunnel:

{{< tabs >}}
{{< tab name="Tailscale" >}}
```sh
tailscale funnel 8000
```
[Funnel](https://tailscale.com/kb/1223/funnel) gives your computer a fixed address, such as `https://laptop.example.ts.net`.
{{< /tab >}}
{{< tab name="Cloudflare" >}}
```sh
cloudflared tunnel --url http://localhost:8000
```
A [quick tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/trycloudflare/) needs no account, but gets a new address each time. Use a named tunnel for one that stays.
{{< /tab >}}
{{< tab name="ngrok" >}}
```sh
ngrok http 8000
```
[ngrok](https://ngrok.com/docs/getting-started/) needs a free account.
{{< /tab >}}
{{< /tabs >}}

Start the reviewer with that address **before** you create the App, and it gets its webhook:

```sh
export PUBLIC_URL=https://laptop.example.ts.net
FORGE=github SANDBOX=railway AGENT=claude uv run pr-reviewer
```

Everything else that needs a public address works then too: pictures in comments, and signing in to read a report. If the address changes, [update the App on GitHub](../reference/github-app/#if-you-change-the-address).

{{< callout type="info" >}}
Use a separate App for this, and install it on a repository for testing. The tunnel makes your reviewer public, so keep the sign-in link to yourself.
{{< /callout >}}

## Review a pull request by hand

With everything connected, and the same variables set:

```sh
uv run pr-reviewer review owner/name#123
```

This posts a real review. It works without webhooks, and in repositories that are switched off.

## Where things are

{{< filetree/container >}}
  {{< filetree/folder name="src/pr_reviewer" >}}
    {{< filetree/file name="review.py, replies.py, fixes.py, conflicts.py" >}}
    {{< filetree/file name="environment.py, app_check.py, explain.py" >}}
    {{< filetree/file name="reports.py, projections.py" >}}
    {{< filetree/folder name="plugins" >}}
      {{< filetree/file name="interfaces.py, fakes.py, external.py" >}}
    {{< /filetree/folder >}}
    {{< filetree/folder name="web" state="closed" >}}
      {{< filetree/file name="templates" >}}
    {{< /filetree/folder >}}
  {{< /filetree/folder >}}
  {{< filetree/folder name="plugins" >}}
    {{< filetree/file name="forge-github" >}}
    {{< filetree/file name="agent-claude" >}}
    {{< filetree/file name="sandbox-railway" >}}
  {{< /filetree/folder >}}
  {{< filetree/file name="tests" >}}
  {{< filetree/file name="website" >}}
{{< /filetree/container >}}

## Live tests

Most tests need no accounts. These use a GitHub App you connected, on a repository you can throw away:

```sh
PR_REVIEWER_TEST_GITHUB_REPO=owner/name uv run pytest plugins/forge-github
```

## These docs

They are a [Hugo](https://gohugo.io/) site in `website/`. With Hugo and Go installed:

```sh
cd website
hugo server
```
