---
title: Before you start
description: The accounts, tools and plans that PR Reviewer needs, and what running it costs.
weight: 1
---

## Is it right for your repositories?

{{< callout type="warning" >}}
**Use it on your own or your team's repositories**, where you trust everyone who can open a pull request. Not on public ones that take pull requests from strangers. The code of a pull request can reach your Claude credential. [Security](../../operate/security/) has the details.
{{< /callout >}}

## Accounts

| You need | For |
|---|---|
| **GitHub**, with the right to create a GitHub App on the account or organization that owns the repositories | reading pull requests, commenting, pushing fixes |
| **Railway**, on the Hobby plan or higher | running the reviewer and the sandboxes |
| **Claude**, a subscription that includes Claude Code, or an API key | the reviewing itself |

Railway's Free and Trial plans limit a sandbox to 2 vCPU and 2 GB of memory. That is too little for most apps. On Hobby a sandbox can have up to 8 of each, on Pro up to 24.

## Tools on your computer

- [Git](https://git-scm.com/downloads)
- [Node.js](https://nodejs.org/) 22 or newer
- the [Railway CLI](https://docs.railway.com/cli)
- [Claude Code](https://code.claude.com/docs/en/setup), if you want to use a subscription

You only need them to install and update. Nothing runs on your computer afterwards.

## What it costs

**The reviewer** is one small service that is always on, with a volume of up to 5 GB.

**Sandboxes** cost what they use while they run. Most live for a few minutes. See [Railway's prices](https://railway.com/pricing).

**Claude** is the largest part. A review of a small pull request uses about $0.40 to $1.00 worth of tokens at API prices with the default model, Claude Opus 5.6. Explaining the change and trying out the app are extra runs, and you can switch each off. With a subscription, this counts towards its limits instead. [Costs](../../operate/costs/) shows how to spend less.
