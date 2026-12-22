<p align="center"><img src="website/static/images/logo.svg" width="56" height="56" alt=""></p>
<h1 align="center">PR Reviewer</h1>
<p align="center">A self-hosted pull request reviewer that runs your app, shows you what changed, and fixes what you tell it to.</p>
<p align="center"><a href="https://pr-reviewer-docs.up.railway.app/"><b>Documentation</b></a> · <a href="https://pr-reviewer-docs.up.railway.app/docs/getting-started/">Install it on Railway</a> · <a href="https://pr-reviewer-docs.up.railway.app/docs/reference/commands/">Commands</a></p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="website/assets/images/report-top-dark.webp">
  <img src="website/assets/images/report-top-light.webp" alt="The report of a pull request: what it changes, before and after in words, and what is worth checking yourself">
</picture>

## What it does

- **Reviews** every pull request in a sandbox, with the whole repository at hand, and comments on the lines it is about.
- **Answers** when you reply to a comment. Ask, disagree, or say "yes, fix it".
- **Fixes** what you ask for, one commit per problem, tested with your tests. It resolves merge conflicts too.
- **Runs your app** with the change, shows pages before and after, and uses it in a browser like a user would.
- **Explains** the change step by step, in a report you can act on or hand to your own coding agent.

It is a GitHub App of your own. It runs on your [Railway](https://railway.com) project and uses your Claude subscription or API key.

> [!WARNING]
> Only use it on repositories where you trust everyone who can open a pull request, not on public ones that take pull requests from strangers. [Why](https://pr-reviewer-docs.up.railway.app/docs/operate/security/)

## Install

You need Git, Node.js 22 or newer and the [Railway CLI](https://docs.railway.com/cli).

```sh
git clone https://github.com/teamwebhq/reviewer.git && cd reviewer
railway login
railway init --name pr-reviewer
railway environment new sandboxes        # pull requests run here
railway environment link production      # the reviewer runs here
(cd deploy/railway && npm install)
railway config apply --file deploy/railway/railway.ts
railway domain --service reviewer --port 8000
railway up --ci --service reviewer
railway logs --service reviewer --lines 200 | grep "sign in"
```

Open the link from the last command, and connect GitHub, Railway and Claude there. The [installation guide](https://pr-reviewer-docs.up.railway.app/docs/getting-started/) explains each step, with pictures, and what it costs.

## Status

Early, and used on real pull requests. GitHub, Railway sandboxes and Claude Code work today. Each is a [plugin](https://pr-reviewer-docs.up.railway.app/docs/contributing/plugins/), so others can be added.

## Development

You need Python 3.14, [uv](https://docs.astral.sh/uv/) and Node.js 22 or newer.

```sh
uv sync
(cd plugins/sandbox-railway && npm install && npm run build)
uv run pytest
```

[Contributing](https://pr-reviewer-docs.up.railway.app/docs/contributing/) shows how to run it and where things are. [docs/PLAN.md](docs/PLAN.md) has the design. The documentation is in [website/](website/).

## License

[MIT](LICENSE)
