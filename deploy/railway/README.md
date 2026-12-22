# Deploying to Railway

Follow the [installation guide](https://pr-reviewer-docs.up.railway.app/docs/getting-started/install/). Its source is [here](../../website/content/docs/getting-started/install.md).

`railway.ts` describes the project: one service with a volume. Apply it to the environment that the reviewer runs in, never to the one for the sandboxes, which has to stay empty. Choose the region at the top of the file before you apply it for the first time.

To use a project you already have, link its environment first:

```sh
railway link    # choose the project, and the environment for the reviewer
```
