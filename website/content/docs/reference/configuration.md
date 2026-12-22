---
title: Configuration
description: The environment variables of the reviewer itself.
weight: 3
---

Set these on the `reviewer` service in Railway. The installation already sets those it needs. Most things you'll want to change are in the web UI instead.

{{< callout type="info" >}}
Variables that you add in the Railway dashboard aren't in `deploy/railway/railway.ts`. Add them there as well, so that the next `railway config apply` keeps them.
{{< /callout >}}

## The service

| Variable | What it is | Default |
|---|---|---|
| `PUBLIC_URL` | the address of the reviewer. It is used in links, webhooks and pictures | the address of the request |
| `SETUP_TOKEN` | the secret in the sign-in link. Changing it signs everyone out | a new one at each start |
| `ENCRYPTION_KEY` | encrypts tokens, keys and variables in the database | none: nothing can be saved |
| `DATABASE_PATH` | the SQLite file. Pictures are kept in `artifacts` next to it | `data/reviewer.db` |
| `KEEP_PICTURES_DAYS` | how long the pictures of a closed pull request are kept | `30` |
| `WORKER_CONCURRENCY` | how many jobs run at once | `4` |
| `PORT` | where it listens | `8000` |

{{< callout type="error" >}}
Without its `ENCRYPTION_KEY`, the saved connections and variables can't be read. If you change or lose it, you have to connect everything again.
{{< /callout >}}

## Plugins

| Variable | On Railway | Default |
|---|---|---|
| `FORGE` | `github` | `fake` |
| `SANDBOX` | `railway` | `fake` |
| `AGENT` | `claude` | `fake` |
| `STORE` | | `disk` |

The `fake` plugins are for tests. What a plugin needs, you enter under **Connections**. You can also set it as `PLUGIN_<KIND>_<OPTION>`, for example `PLUGIN_AGENT_MODEL=sonnet`. That overrides what was saved.

For GitHub Enterprise Server, set `PLUGIN_FORGE_URL` to its address before you create the App. This hasn't been tried on a real one yet.

[Plugins](../../contributing/plugins/) explains how to use others.
