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

Open the sign-in link from the log. GitHub can't send webhooks to a local address, so an App that you create from there has none.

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
