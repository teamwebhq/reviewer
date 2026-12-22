---
title: Install on Railway
linkTitle: Install on Railway
description: One command that creates the Railway project, deploys the reviewer and connects your accounts.
weight: 2
---

Run this in a terminal:

```sh
curl -fsSL https://pr-reviewer-docs.up.railway.app/install.sh | sh
```

It asks you a few questions, shows what it is going to create, and waits for your yes. The whole installation takes about ten minutes. Most of that is waiting for the first build.

## What it asks

{{% steps %}}

### Sign in to Railway

Your browser opens. If you have no account, you can create one there.

### Where to put it

Choose a workspace, a name for the project and a region. Choose the region with care: moving later means moving the volume with the database.

It then lists what it will create, and asks whether to go ahead.

### A token for the sandboxes

The reviewer needs permission to start sandboxes, and Railway only lets you create that yourself. The command opens the page. Create a token for the environment **`sandboxes`**, and paste it. The command checks that it is the right one.

### How to pay for Claude

Use your Claude subscription, or an API key that is billed per use. For a subscription it starts `claude setup-token` for you, or tells you how to get it. Paste what you get. You don't see it on the screen, and it goes straight to your reviewer, which encrypts it.

### Create the GitHub App

Your browser opens the reviewer, and you create the App there with a few clicks. [Connect your accounts](../connect/#github) shows them. The command notices when you're done.

{{% /steps %}}

You can answer "later" to the last three. Then run the command again when you're ready, or use the forms in the reviewer.

Next, [get a first review](../first-review/).

## If it stops halfway

Run the same command again. It looks at what is there and goes on from that point.

The same command also [upgrades](../../operate/updating/) your reviewer later.

## What it creates

One Railway project with two environments:

- **`production`** runs the reviewer: one small service, with a volume for its database and pictures;
- **`sandboxes`** stays empty. The code of pull requests runs there, away from the reviewer.

On your computer it leaves nothing behind, apart from your sign-in to Railway in `~/.railway`.

## Read it before you run it

Piping a script into a shell takes trust. You can also get the code, read it, and start the setup from there. This works on Windows too:

```sh
git clone https://github.com/teamwebhq/reviewer.git
cd reviewer/deploy/railway
npm install
npm run setup
```

The setup itself is [`setup.ts`](https://github.com/teamwebhq/reviewer/blob/main/deploy/railway/setup.ts), next to a description of [the project](https://github.com/teamwebhq/reviewer/blob/main/deploy/railway/railway.ts).

## Open the reviewer later

The setup opens it for you. To sign in on another computer, or after 30 days, you need the link that the reviewer prints when it starts. In the Railway dashboard, open your project, the `reviewer` service and its logs, and search for `sign in`.

{{< callout type="warning" >}}
Whoever has this link can change every setting. If your team shares the Railway project, or you want a link that survives a restart, set [`SETUP_TOKEN`](../../reference/configuration/).
{{< /callout >}}

## A domain of your own

[Add the domain](https://docs.railway.com/networking/domains) to the `reviewer` service in Railway, and set the variable `PUBLIC_URL` to it, such as `https://reviewer.example.com`. Do this before you create the GitHub App. Did you already create it? Then [change its addresses](../../reference/github-app/#if-you-change-the-address) too.
