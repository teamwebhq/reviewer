# PR Reviewer

A self-hosted pull request reviewer driven by a coding agent. Everything platform-facing is a plugin:

- **forge:** the code host;
- **sandbox:** where PR code runs;
- **agent:** the coding agent;
- **store:** where artifacts go.

v1 targets GitHub, Railway Sandboxes and Claude Code. See [docs/PLAN.md](docs/PLAN.md) for the design and roadmap.

**Status:** early. The core skeleton and plugin system exist. The Railway sandbox backend works and passes the conformance suite on real sandboxes. Reviews and the GitHub and Claude plugins come in the next milestones.

## Layout

```
src/pr_reviewer/
  domain.py, events.py   normalized types shared by core and plugins
  plugins/               interfaces, capabilities, loader, JSON-RPC bridge, fakes
  db/                    SQLite (WAL) + Alembic migrations
  jobs.py                durable job queue on SQLite
  app.py                 FastAPI control plane (webhooks, health)
plugins/sandbox-railway/ TypeScript sandbox plugin, run out of process over JSON-RPC
tests/conformance/       suites every plugin of a kind must pass
```

## Development

Requires Python 3.14, [uv](https://docs.astral.sh/uv/) and Node 22+.

```sh
uv sync
(cd plugins/sandbox-railway && npm install && npm run build)
uv run pytest
uv run pr-reviewer            # http://localhost:8000/healthz
```

## Plugins

Choose one plugin per kind with `FORGE`, `SANDBOX`, `AGENT` and `STORE`. Each value is either:
- a registered entry-point name (`fake`, `railway`, …), or
- `exec:<command>` for an out-of-process plugin speaking the JSON-RPC protocol described in `src/pr_reviewer/plugins/external.py`.

Plugin options come from `PLUGIN_<KIND>_<OPTION>` env vars.

Python plugins register under the entry-point groups `pr_reviewer.forges`, `pr_reviewer.sandboxes`, `pr_reviewer.agents` and `pr_reviewer.stores`. To check a plugin, subclass the matching suite in `tests/conformance`.

## License

MIT
