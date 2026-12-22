---
title: Updates and backups
description: Install a newer version, back up the database, and remove the reviewer.
weight: 1
---

## Update

In your checkout:

```sh
git pull
(cd deploy/railway && npm install)
railway config apply --file deploy/railway/railway.ts
railway up --ci --service reviewer
```

The third command shows what would change in your project. Usually that is nothing. The database is updated when the new version starts.

If you use a new computer or a new checkout, first run `railway link` there, and choose the project and `production`.

{{< callout type="info" >}}
There is one copy of the service, so it is down for a moment, and GitHub doesn't send webhooks again by itself. If a pull request was opened just then, comment `/reviewer review`. Reviews that were interrupted start again by themselves.
{{< /callout >}}

## Back up

Everything is on the volume `reviewer-data`: settings, connections, reviews, reports and pictures. Railway can [back up volumes](https://docs.railway.com/volumes/backups) on a schedule. You find that in the service, under **Backups**.

A backup needs the same `ENCRYPTION_KEY` to be of use. It is sealed, so Railway never shows it. Restore into the same service, and it is still there. If you start over in another project, you have to connect your accounts again.

## Remove

1. Delete the project in Railway, under **Settings**.
2. Delete the GitHub App: on GitHub, in the settings of the account that owns it, under **Developer settings** → **GitHub Apps**.
3. If you made a Claude API key for it, delete that too.

Its comments and commits stay on GitHub.
