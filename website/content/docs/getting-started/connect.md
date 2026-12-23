---
title: Connect your accounts
description: Create the GitHub App, give the reviewer a place to run code, and give it Claude.
weight: 3
---

The [installation](../install/) takes you through this. This page shows the same in detail, for when you want to do it later or change something.

Open **Connections** in the reviewer. It has a form for each of the three accounts. What you enter is encrypted before it is stored, and never shown again.

{{< pic name="connections" alt="The Connections page before anything is connected, with forms for the GitHub App and the Railway token" >}}

## GitHub

The reviewer works as a GitHub App of your own. You don't have to fill in permissions or webhooks: the reviewer sends them along.

{{% steps %}}

### Name your robot

Its comments and commits come from this name. App names are unique across GitHub, so the form suggests some that are unlikely to be taken, such as `K7-X4 Inspector` or `Rusty QV-38`. **Show others** has more, or write your own.

### Say who will own it

Enter the name of the **organization** that owns your repositories. For repositories on your personal account, leave it empty. The App is private, so it can only be installed on the account that owns it.

Press **Continue**, and again on the next page to go to GitHub.

### Create it on GitHub

The name is filled in. If someone has it already, GitHub says so, and you can change it there. Press **Create GitHub App**, and you are sent back to the reviewer.

### Install it

Press **Install it on GitHub**, and choose the repositories it may use. If you skip this, **Repositories** and **Connections** offer it again. You can choose all of them: the reviewer leaves each alone until you switch it on.

### Give it a face

This is optional. Pick one of the twelve robots to download its picture. Then follow the link to the App's settings, and upload it under **Display information**. GitHub has no way for the reviewer to do this for you.

### Choose repositories

Once the App is installed, press **Choose repositories** to pick the ones it reviews.

{{< pic name="faces" alt="Twelve pictures of robots to choose from, on wheels, on tracks, on three legs and hovering" >}}

{{% /steps %}}

Connections now shows the App's name:

{{< pic name="connected" alt="The Connections page showing that the GitHub App k7-x4-inspector is connected" >}}

Under **Picture**, you can give it another face at any time.

[GitHub permissions](../../reference/github-app/) lists what the App may do, and why.

## Railway

The reviewer needs a token to start sandboxes.

{{% steps %}}

### Create the token

In the [Railway dashboard](https://railway.com/dashboard), open your project, then **Settings** → **Tokens**. Create a token for the **`sandboxes`** environment.

{{< callout type="warning" >}}
Not for `production`. Sandboxes are created in the environment that the token belongs to, and can reach what runs there.
{{< /callout >}}

### Save it

Paste it under **Sandboxes** and press **Save**.

{{% /steps %}}

## Claude

{{< pic name="connections-claude" alt="The part of the Connections page for the agent: a long-lived token or an API key, and the model" >}}

Fill in one of the two:

{{< tabs >}}
{{< tab name="Subscription" >}}
On your computer, run:

```sh
claude setup-token
```

It opens your browser, and then prints a long-lived token. Paste that under **Long-lived token**. Reviews count towards your subscription's limits.
{{< /tab >}}
{{< tab name="API key" >}}
Create a key in the [Claude Console](https://platform.claude.com/settings/keys) and paste it under **API key**. You pay for what is used. A key of its own makes that easy to follow.
{{< /tab >}}
{{< /tabs >}}

If you save both, the long-lived token is used.

Leave **Model** empty for Claude Opus 5.6, or enter another one, such as `sonnet`, which costs about half and misses a little more.

Everything is connected. Next, [get a first review](../first-review/).
