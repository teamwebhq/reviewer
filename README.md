# PR Reviewer

A self-hosted pull request reviewer driven by a coding agent. Everything platform-facing is a plugin:

- **forge:** the code host;
- **sandbox:** where PR code runs;
- **agent:** the coding agent;
- **store:** where artifacts go.

v1 targets GitHub, Railway Sandboxes and Claude Code. See [docs/PLAN.md](docs/PLAN.md) for the design and roadmap.

**Status:** early. The core skeleton and plugin system exist. The Railway sandbox backend works and passes the conformance suite on real sandboxes. The GitHub plugin and the setup wizard work, and the plugin passes its suite on real GitHub. Webhooks have only been tested with sample payloads. The Claude plugin runs Claude Code in a sandbox. Reviews work end to end. It deploys to Railway. Replies and fixes come next.

## Layout

```
src/pr_reviewer/
  domain.py, events.py   normalized types shared by core and plugins
  plugins/               interfaces, capabilities, loader, JSON-RPC bridge, fakes
  db/                    SQLite (WAL) + Alembic migrations
  jobs.py                durable job queue on SQLite
  review.py              the review flow
  app.py                 FastAPI control plane (webhooks, health)
  setup.py               setup wizard; plugin_settings.py stores its answers encrypted
plugins/forge-github/    GitHub plugin: webhooks, reviews, check runs, pushes
plugins/agent-claude/    Claude Code plugin
plugins/sandbox-railway/ TypeScript sandbox plugin, run out of process over JSON-RPC
tests/conformance/       suites every plugin of a kind must pass
```

## Deployment

See [deploy/railway](deploy/railway/README.md).

## Development

Requires Python 3.14, [uv](https://docs.astral.sh/uv/) and Node 22+.

```sh
uv sync
(cd plugins/sandbox-railway && npm install && npm run build)
uv run pytest
uv run pr-reviewer            # http://localhost:8000/healthz
```

### Connecting GitHub

```sh
export ENCRYPTION_KEY=$(openssl rand -hex 32)   # keep it: saved settings can't be read without it
FORGE=github uv run pr-reviewer
```

Open the setup link printed in the log and create the GitHub App there. Its private key goes straight into the reviewer's database, encrypted. On a public address, set `PUBLIC_URL` so that GitHub can send webhooks. An App created from a local address has no webhook.

### Reviewing a pull request by hand

Set `SANDBOX=railway` and `AGENT=claude` too, and fill in both on the setup page. Then:

```sh
uv run pr-reviewer review owner/name#123
```

A deployment that gets webhooks does this by itself for new and updated pull requests, and when someone with write access comments `/reviewer review`. It skips drafts.

### Live tests

The GitHub live tests use that App on a throwaway repository: `PR_REVIEWER_TEST_GITHUB_REPO=owner/name uv run pytest plugins/forge-github`.

## Security: only use it on repositories you trust

The reviewer trusts everyone who can open a pull request. In the sandbox, the agent follows the repository's own instructions, hooks and MCP servers, can run any command, and has your Claude credential in its environment. A malicious pull request could therefore steal that credential or use it up. Code runs only in the sandbox, which has a read-only token for that one repository and never the GitHub App's key.

So install it on your own or your team's repositories, not on public ones that take pull requests from strangers.

## Plugins

Choose one plugin per kind with `FORGE`, `SANDBOX`, `AGENT` and `STORE`. Each value is either:
- a registered entry-point name (`fake`, `railway`, …), or
- `exec:<command>` for an out-of-process plugin speaking the JSON-RPC protocol described in `src/pr_reviewer/plugins/external.py`.

Plugin options come from the setup wizard at `/setup`. `PLUGIN_<KIND>_<OPTION>` env vars override them.

Python plugins register under the entry-point groups `pr_reviewer.forges`, `pr_reviewer.sandboxes`, `pr_reviewer.agents` and `pr_reviewer.stores`. To check a plugin, subclass the matching suite in `tests/conformance`.

## License

MIT
