---
title: Upgrades and backups
description: Get a newer version, back up the database, and remove the reviewer.
weight: 1
---

## Upgrade

Run the command that you installed it with:

```sh
curl -fsSL https://pr-reviewer-docs.up.railway.app/install.sh | sh
```

It finds your reviewer, shows what is new, and asks before it does anything. Then it:

1. waits until the reviewer has finished what it is working on, or goes ahead if you prefer;
2. makes a backup of the volume;
3. builds the new version and starts it. If it doesn't start, the old one keeps running.

Your settings stay as they are, also variables that you added in the Railway dashboard. If an upgrade would delete or replace something in your project, it stops and says so.

There is one copy of the service, so it is down for a moment. If a pull request is opened just then, GitHub doesn't tell the reviewer again. Comment `/reviewer review` on it.

{{< callout type="info" >}}
To upgrade from a script, add `--yes`: `curl -fsSL … | sh -s -- --yes`. It then asks nothing. To get a certain version, set `REVIEWER_REF` to its commit, tag or branch.
{{< /callout >}}

### Go back to the version before

In Railway, open the `reviewer` service and its **Deployments**, and choose **Rollback** on the previous one. If the new version changed the database, restore the backup too.

## Back up

Everything is on the volume `reviewer-data`: settings, connections, reviews, reports and pictures. Railway can [back up volumes](https://docs.railway.com/volumes/backups) on a schedule. You find that in the service, under **Backups**.

A backup needs the same `ENCRYPTION_KEY` to be of use. It is sealed, so Railway never shows it. Restore into the same service, and it is still there. If you start over in another project, you have to connect your accounts again.

## Remove

1. Delete the project in Railway, under **Settings**.
2. Delete the GitHub App: on GitHub, in the settings of the account that owns it, under **Developer settings** → **GitHub Apps**.
3. If you made a Claude API key for it, delete that too.

Its comments and commits stay on GitHub.
