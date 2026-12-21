# PR Reviewer — Plan

An open-source (MIT), self-hosted PR reviewer that uses a coding agent. **Everything platform-facing is a plugin:**
- the code host (**forge**);
- where PR code runs (**sandbox**);
- the coding **agent**;
- where artifacts are stored;
- how the reviewer itself is deployed.

v1 ships one plugin of each kind: **GitHub**, **Railway Sandboxes**, **Claude Code**, and a Railway deployment. Railway is the polished, documented install path. It:
- takes replies to its comments;
- fixes issues by committing to the PR;
- resolves merge conflicts;
- can start the project under review in a sandbox to test it and screenshot it;
- explains each PR through a walkthrough and structural "projections" in a web view.

**Design rule: the core knows nothing about any particular stack.** Languages, frameworks, databases and seeding are not built in. Each repo describes itself through shell commands in its config, and anything stack-specific (route extraction for Flask, schema dumps for MariaDB, …) is an optional **pack** that uses the same public interface a user's own script would.

## Goals for the open-source project

- **Deploy in minutes, on Railway:**
  - the whole deployment is defined in Railway IaC in TypeScript (`.railway/railway.ts`), installed with `railway config apply` (see [Installing](#installing-on-railway));
  - one service, SQLite on a volume, a Railway bucket; no Redis and no Postgres;
  - a first-run wizard that sets up each active plugin. For GitHub, it creates the GitHub App for you through the App Manifest flow.
- **Useful at every level of setup.** A repo gets value with no config, and more as it describes itself:

  | Tier | Repo provides | You get |
  |---|---|---|
  | 0. Review | nothing | review comments, replies, fixes, merge-conflict resolution (Claude works from the checkout) |
  | 1. Test | `test` command (+ optional `setup`) | fixes and conflict resolutions are verified by tests before they're pushed |
  | 2. Run | `start` + `ready` | preview URL, screenshots, runtime projections (schema, routes, outbound calls) |

- **Pluggable everywhere:**
  - platforms: forge, sandbox, agent, storage, deployment ([Plugin architecture](#plugin-architecture));
  - repos: projection packs, stub services.

  The core never imports GitHub, Railway or Claude code directly.
- **One deployment = one forge identity** (for GitHub, one GitHub App), installable on any number of your repos and orgs. It is not a multi-tenant SaaS.

## Stack

| Concern | Choice |
|---|---|
| Language | Python 3.14, `uv` |
| Web | FastAPI + Jinja + HTMX; Cytoscape.js for graphs (pinned CDN, no front-end build) |
| Forge plugin (v1) | **GitHub**: `githubkit` (App auth, REST + GraphQL, async) |
| Agent plugin (v1) | **Claude Code**: headless `claude -p` inside the sandbox; `claude-agent-sdk` in the control plane for light, tool-less calls. Default model `claude-opus-5-5`, configurable. Auth: `ANTHROPIC_API_KEY` (recommended for teams and orgs) or `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token` (individuals using their own subscription) |
| Sandbox plugin (v1) | **Railway Sandboxes**, written in **TypeScript** on Railway's official sandbox SDK, run as an out-of-process plugin (see below) |
| Storage plugin (v1) | **S3-compatible**, pointed at the Railway bucket; local disk for development |
| Deployment (v1) | **Railway IaC in TypeScript** (`.railway/railway.ts`, GA), Dockerfile build from this repo |
| DB | SQLite (WAL) on a volume + SQLAlchemy 2 + Alembic; Litestream backup through the storage plugin |
| Jobs | Job table in SQLite + in-process asyncio workers; periodic tasks (conflict sweep, snapshot refresh, sandbox reaper) on an in-process scheduler |

**Rule: anything that talks to Railway is TypeScript** (IaC and the sandbox plugin), using Railway's GA TypeScript tooling. The core and the other v1 plugins are Python. The Docker image ships Python 3.14 and Node 22.

Running as one replica, because SQLite, is fine: the heavy work runs in sandboxes.

## Architecture

```
 forge ──webhooks──▶ ┌──────────── control plane (1 replica, Python) ──────────────────────┐
 (GitHub)            │ core: jobs · findings · scoring · lifecycle · projections · web view  │
                     │       knows only plugin interfaces + normalized domain types          │
                     │ ┌─────────────┐ ┌──────────────┐ ┌─────────────┐ ┌──────────────┐     │
                     │ │ Forge       │ │ Sandbox      │ │ Agent       │ │ Storage      │     │
                     │ │ github (py) │ │ railway (ts, │ │ claude (py) │ │ s3 (py)      │     │
                     │ │             │ │ out-of-proc) │ │             │ │              │     │
                     │ └─────────────┘ └──────┬───────┘ └─────────────┘ └──────────────┘     │
                     └────────────────────────┼──────────────────────────────────────────────┘
                                              │ Railway TypeScript SDK
                     ┌────────────────────────▼─── Railway Sandbox (one per job) ─────────────┐
                     │ checkout · repo's setup/start/test · Playwright · extractors            │
                     │ agent CLI (claude -p …) launched via the Agent plugin                   │
                     │ exposed port → preview URL                                              │
                     └─────────────────────────────────────────────────────────────────────────┘
```

## Plugin architecture

### Plugin kinds

The core depends only on these interfaces and on normalized domain types (`Repo`, `PullRequest`, `Thread`, `Comment`, `Finding`, `Patch`, `Sandbox`, `AgentTask`, …). No GitHub, Railway or Claude type crosses the boundary.

```python
class Forge(Protocol):                       # v1: github
    def webhook_router(self) -> APIRouter                    # verify + normalize into core events
    async def clone_credentials(self, repo, *, write=False) -> CloneCreds
    async def get_pull_request(self, ref) -> PullRequest
    async def post_review(self, pr, findings) -> list[CommentRef]
    async def reply(self, thread, body) -> CommentRef
    async def resolve_thread(self, thread) -> None
    async def push(self, pr, patches) -> CommitRef
    async def mergeability(self, pr) -> Mergeability          # GitHub: GraphQL `mergeable` polling
    async def set_status(self, pr, status) -> None            # GitHub: check runs
    async def permission(self, repo, user) -> Permission
    def user_login(self) -> OAuthFlow                         # web view sign-in
    def setup_steps(self) -> list[SetupStep]                  # GitHub: App Manifest flow

class SandboxProvider(Protocol):             # v1: railway (TypeScript, out-of-process)
    capabilities: set[Capability]                             # SNAPSHOT, FORK, PUBLIC_URL, DOCKER, ...
    async def create(self, *, labels, from_snapshot=None, resources, expose_port=None) -> Sandbox
    async def exec(self, sb, cmd, *, env, cwd, timeout) -> AsyncIterator[ExecEvent]
    async def read_file(self, sb, path) -> bytes
    async def write_file(self, sb, path, data) -> None
    async def snapshot(self, sb, name) -> SnapshotRef
    async def delete_snapshot(self, snapshot) -> None
    async def fork(self, sb, *, labels, resources) -> Sandbox
    async def destroy(self, sb) -> None
    async def list(self, *, labels) -> list[Sandbox]          # for the reaper
    def setup_steps(self) -> list[SetupStep]                  # Railway: project token

class Agent(Protocol):                       # v1: claude
    def ensure_installed(self) -> list[str]                   # commands run in the sandbox
    async def run(self, sb, task: AgentTask) -> AgentResult   # review | fix | resolve_conflicts | walkthrough
    async def complete(self, prompt, schema) -> dict          # light, tool-less calls in the control plane
    def setup_steps(self) -> list[SetupStep]                  # Claude: API key or OAuth token

class ArtifactStore(Protocol):               # v1: s3 (Railway bucket)
    async def put(self, key, data, content_type) -> None
    async def get(self, key) -> bytes
    async def url(self, key, ttl) -> str
```

- **`AgentTask` is agent-neutral:** kind, workdir, prompt (written by the core), the JSON Schema the output must match, permission mode, timeout and budget. The plugin turns it into its CLI. The **core** validates the output against the schema, so the guarantee that a walkthrough or finding never points at something nonexistent doesn't depend on which agent is running.
- **Repo-local extensions stay as before:** projection packs, stubs.
- **Deployment recipes are not runtime plugins.** They're directories under `deploy/`: `railway/` (TypeScript IaC) in v1. Others (Fly, Docker Compose, Kubernetes) can follow later.

### How plugins load

- **In-process (Python):** a package registers itself under an entry point: `pr_reviewer.forges`, `pr_reviewer.sandboxes`, `pr_reviewer.agents` or `pr_reviewer.stores`. v1's GitHub, Claude and S3 plugins live in this repo but are written exactly like third-party plugins.
- **Out-of-process (any language):** a plugin can be an executable that speaks **JSON-RPC 2.0 over stdio**:
  - the same method names as the Python interface;
  - streaming (`exec` output) as notifications;
  - a `describe` handshake that returns the kind, the capabilities and the setup steps.

  A generic Python proxy implements the Protocol by forwarding to the process, so the core can't tell the difference. **The Railway sandbox plugin is the first out-of-process plugin:** TypeScript on Railway's official SDK, which holds one connection per sandbox (faster than the HTTP API). It's started once, kept alive, and restarted if it crashes.
- **Selection:** the deployment's config picks one active plugin per kind (`FORGE=github`, `SANDBOX=railway`, `AGENT=claude`, `STORE=s3`). A repo's `.reviewer.yml` can override the agent and model (`agent: { name: claude, model: claude-opus-5-5 }`). The data model carries a `forge` column on every forge-owned row, so running several forges at once can come later without a migration.
- **Conformance suites:** one pytest suite per kind (`tests/conformance/forge`, `sandbox`, `agent`) that any plugin, in-process or out-of-process, must pass. Core tests run against in-memory fakes of every kind.
- **Capabilities, not names:** the core branches on capabilities (`SNAPSHOT`, `FORK`, `PUBLIC_URL`, `THREAD_RESOLVE`, `CHECKS`, `STRUCTURED_OUTPUT`, …), never on `if provider == "railway"`. Features degrade cleanly. For example, a sandbox without `SNAPSHOT` reruns setup each time, and a forge without `THREAD_RESOLVE` replies "resolved" instead.

### v1 sandbox plugin: Railway Sandboxes

Chosen as the first sandbox plugin after comparing Railway, Fly Sprites, Cloudflare and DigitalOcean ([sandbox-providers.md](sandbox-providers.md)). The others stay candidates for later plugins.

- **Implementation:** `plugins/sandbox-railway/`, TypeScript on Railway's official sandbox SDK (Node 22+), out-of-process over JSON-RPC. It maps the interface onto Railway:
  - `create` from the image or a checkpoint;
  - `exec` with streaming output, including 15+ minute agent runs;
  - file read/write;
  - checkpoint, fork, destroy;
  - domains, set at creation.
- **A dedicated, empty Railway environment for sandboxes** (`sandboxes`). Public preview domains require `PRIVATE` network mode, which would otherwise expose the environment's private network to untrusted PR code. With no services in that environment, there is nothing to reach.
- **Railway token:** a project token scoped to `sandboxes`. IaC can't create tokens, so the plugin's setup step asks you to paste one, with a deep link to the right page.
- **Sizes:** set per repo in `.reviewer.yml` (`environment.resources: {cpu, memory_gb}`), capped by the user's plan. Hobby or above is needed; the free tier (2 vCPU / 2 GB, 5-min idle) is too small.
- **Reaper:** every sandbox is labelled with its run id. Railway has no sandbox names or labels, so the plugin keeps them in a file inside the sandbox and `list` never returns a sandbox without one. Anything older than its job plus TTL is destroyed by a periodic task, so a crash never leaves sandboxes running and billing.
- **`docker exec`:** a reported Railway bug made it enter the wrong filesystem. It did not reproduce in the spike (2026-12-21): exec-based healthchecks, `service_healthy` and `compose exec -T` all worked. The [fallback mitigations](sandbox-providers.md#if-docker-exec-stays-broken-on-a-provider) are not being built unless it comes back.
- **Egress:** Railway has no egress policy, so the reviewer installs `nftables` rules in the sandbox VM (the `DOCKER-USER` chain), plus the egress-proxy container described under External services.

### Trust boundary

**Repositories are trusted** (decided 2026-12-21): the reviewer is for your own and your team's repos, and we document that instead of defending against hostile PRs. The agent loads the repo's own configuration, has a shell, and has the Claude credential in its environment. If public repos are ever supported, `claude -p` needs `--setting-sources=user --strict-mcp-config --disable-slash-commands` and no `Bash`: tested in a sandbox, that kept a planted repo's hooks, MCP servers and instructions from loading, and kept reads inside the repo.

PR code still runs only in the sandbox:

- The sandbox gets a **read-only**, repo-scoped, short-lived installation token for cloning, and the Claude credential. It is destroyed after the job.
- The sandbox **never gets push credentials**. The control plane pulls fix commits out (`git format-patch` through `read_file`), checks them (changed paths, no edits under `.github/workflows` unless allowed), and pushes as the App.
- Only repo collaborators with write access can trigger anything that pushes.

## Installing on Railway

### What the IaC file defines

`.railway/railway.ts` uses Railway's GA TypeScript IaC (`npm install railway`, imports from `railway/iac`) and defines everything:

| Resource | Details |
|---|---|
| `reviewer` service | built from this repo's Dockerfile; 1 replica; healthcheck `/healthz`; volume at `/data` (SQLite) |
| `artifacts` bucket | screenshots, logs, projection snapshots, Litestream backups |
| generated secrets | `SECRET_KEY`, `ENCRYPTION_KEY`: `secret(64)`, sealed, generated on first apply and kept afterwards |
| `sandboxes` environment | no resources at all, only a home for sandboxes |

The GitHub App credentials, the Claude credential and the Railway token are **not** env vars. The setup wizard collects them and stores them encrypted in SQLite, so the IaC file never has to `preserve()` user-entered secrets, and nothing has to be pasted into the Railway dashboard.

Sketch, built from the option names in Railway's TypeScript IaC reference. The exact function signatures, and how the bucket's credentials are referenced, are confirmed in milestone 1:

```ts
// .railway/railway.ts
import { defineRailway, project, service, volume, bucket, github } from "railway/iac";

export default defineRailway((ctx) => {
  if (ctx.isEnvironment("sandboxes")) return project("pr-reviewer", { resources: [] }); // deliberately empty

  const data = volume("reviewer-data", { sizeMB: 5120 });
  const artifacts = bucket("reviewer-artifacts");
  const reviewer = service("reviewer", {
    source: github("<org>/pr-reviewer", { branch: "release" }),
    build: { builder: "DOCKERFILE", dockerfilePath: "Dockerfile" },
    volumeMounts: { "/data": data },
    healthcheck: "/healthz",
    replicas: 1,
    env: {
      DATABASE_PATH: "/data/reviewer.db",
      FORGE: "github", SANDBOX: "railway", AGENT: "claude", STORE: "s3",
      SECRET_KEY: { generator: "${{secret(64)}}", isSealed: true },
      ENCRYPTION_KEY: { generator: "${{secret(64)}}", isSealed: true },
      // bucket credentials wired by reference to `artifacts`
    },
  });
  return project("pr-reviewer", { resources: [reviewer, data, artifacts] });
});
```

### Install flow

`deploy/railway/install.sh` wraps the Railway CLI. Since Railway tooling is TypeScript, this could also be an `npx` installer:

```
railway login
railway init --name pr-reviewer            # new project in your workspace
railway environment new sandboxes
railway config apply --yes                  # creates service, volume, bucket, secrets
railway domain --service reviewer           # generated domains aren't managed by IaC
open https://<domain>/setup                 # wizard: GitHub App (manifest flow), Claude credential, Railway token
```

- **Upgrades:** `git pull && railway config apply`. Database migrations run at app start, not as a pre-deploy step, because the volume must be mounted for SQLite.
- **One-click "Deploy on Railway" button:** Railway's IaC docs don't cover templates. We'll check whether a template can be produced from an IaC project. If it can, the button becomes the easiest path, with IaC still the source of truth. Until then, the 5-line install is the supported path.
- **Image vs. source:** deploying from a published image (`ghcr.io/<org>/pr-reviewer:<version>`) would avoid forks and make pinning versions trivial. That depends on IaC supporting image sources, so milestone 1 checks it. The fallback is GitHub source on a `release` branch.
- **Deprecation:** `railway.json` / `railway.toml` stop being read on 2027-01-01, so the project uses IaC only and ships no Config-as-Code file.

## Repo config: `.reviewer.yml`

Everything is optional. The minimum for tier 0 is no file at all.

```yaml
review:
  min_severity_to_post: 20
  ask_below_confidence: 50
  ignore_paths: ["**/*.lock", "dist/**"]
  instructions: docs/REVIEWING.md      # optional house rules, fed to Claude
autofix:
  enabled: true
  severity: 70
  confidence: 85
  max_commits_per_pr: 5
conflicts:
  auto_resolve: true

environment:
  compose: docker-compose.yml          # optional: turns on compose-aware features
  setup:                               # expensive, done once and cached in a snapshot
    - docker compose build
    - ./scripts/seed-test-data.sh      # anything: SQL dumps, fixtures, a CLI
  cache:                               # when to rebuild the snapshot
    key_files: [docker-compose.yml, "**/Dockerfile", "**/*.lock", scripts/seed-test-data.sh]
    key_command: ./scripts/seed-version.sh   # optional: prints a string, e.g. a dump's ETag
    max_age: 7d
  before_snapshot: docker compose stop # quiesce DBs so the disk is consistent
  start:                               # every job, on the PR head
    - docker compose up -d
    - docker compose run --rm web ./migrate
  ready: { url: "http://localhost:3000/healthz", timeout: 300 }
  test: docker compose run --rm web pytest -q
  variables: default                   # variable set from the web view
  resources: { cpu: 8, memory_gb: 8 }  # Railway sandbox size, capped by your plan

preview:
  port: 3000
  ttl_minutes: 60
  screenshots:
    login:                             # optional Playwright login steps
      url: /login
      fill: { "#email": "$PREVIEW_USER", "#password": "$PREVIEW_PASS" }
      submit: "button[type=submit]"
    routes: ["/", "/settings"]
    infer_from_diff: true

externals:                             # egress policy for the app under test
  allow: [api.stripe.com, "*.sentry.io"]
  stub: { smtp: mailpit, s3: minio }   # from the stub catalog, or your own container
  default: block

projections:
  use:
    - compose
    - deps
    - repo_map
    - env
    - outbound
    - screens
    - sql-schema:   { engine: mysql, service: db, databases: [app] }
    - flask-routes: { service: web, app: "app:create_app()" }
  custom:
    - name: feature-flags
      extract: docker compose run --rm web bin/dump-flags --json
      render: table
```

**Onboarding without hand-writing this:** `/reviewer init`, or a button in the web view. Claude inspects the repo, drafts a `.reviewer.yml` (suggesting packs it recognises), and opens a PR with it. That PR is itself a test: the reviewer runs setup and start against it and reports what worked.

## Environment lifecycle and caching

Generic, driven by the repo's own commands:

1. **Checkpoint build** (when the cache key changes or the checkpoint is older than `max_age`): fresh sandbox → clone the default branch → write variables → run `setup` → run `before_snapshot` → Railway checkpoint, named from `hash(key_files contents, key_command output, setup commands)`.
2. **Per job:** create a sandbox from the checkpoint → check out the PR head → write variables → `start` → wait for `ready` → do the job → extractors and screenshots → destroy, or keep alive for the preview TTL (the idle timeout is set to match).
3. **Base side:** booted from the same checkpoint (which is the default branch), in parallel with the head side, for base snapshots and screenshots. Cached per (base SHA, checkpoint).
4. **Docker volumes survive checkpoints** (confirmed in the spike with a 4.9 GB Postgres volume), so no warm-sandbox fallback is needed. In-VM firewall rules do not survive, so they are reapplied on every boot.
5. **Long runs:** `claude -p` and slow commands use the SDK's durable exec, which streams output and reattaches after a dropped connection. It can lose the middle of very large output (over ~8 MiB unread), so commands that produce that much write to a file.
6. **Regions:** checkpoints boot in the region where they were captured. A reported checkpoint-restore problem in `europe-west4` did not reproduce there in the spike.

How a repo seeds its data is entirely its own business. Slow seeding only affects how fresh the snapshot is, never how long a PR waits.

## Variables and secrets

- **Per-repo named variable sets**, managed in the web view. Each variable has a key, a value, a secret flag, and a target: an env file path, or a compose service (via a generated `compose.override.yml`).
- **Two scopes:**
  - **setup:** e.g. credentials for fetching test data. Only the snapshot build gets them.
  - **runtime:** every job gets them.
- **Storage:** encrypted at rest with a key from the deployment's env. Secrets are write-only in the UI.
- **Leak guard:** everything leaving the sandbox (comments, commits, logs, DOM text) is scanned for secret values and redacted. Docs say to use test-mode credentials, because Claude in the sandbox can read them.
- **Import from `.env`**, plus a "missing variables" hint when the PR's code reads env vars that aren't set.

## External services: allow, stub or block

- **Allow:** real hosts, with test credentials from the variable set.
- **Stub:**
  - a **stub catalog** of small container definitions shipped with the project: `mailpit` (SMTP + UI), `minio` (S3), `wiremock` (generic HTTP mocks driven by files in the repo);
  - or point a stub at your own image.

  Stubs are injected through the compose override, and their connection env vars are rewritten to point at them.
- **Block:** the default.
- **Enforcement when `compose` is set:** containers get `HTTP(S)_PROXY` → egress-proxy container (allow-list + request log). A `DOCKER-USER` rule (nftables, which Railway's dockerd uses) drops direct egress from the compose network. Claude and git on the sandbox host are unaffected. Railway has no platform egress policy, so this in-VM rule is the only enforcement. The spike proved it blocks direct egress from containers while the host and container-to-container traffic keep working. **Known gap:** containers can still resolve DNS names, which leaves DNS as a possible way to leak data.
- **Without compose:** proxy env vars are set for `start` and `test` commands. This is best effort, and the docs say so.
- The proxy log feeds the `outbound` projection.

## Scoring

Each finding gets a **severity** (0–100: how much it matters) and a **confidence** (0–100: how sure Claude is that it's real and knows the fix).

| Condition | Action |
|---|---|
| severity ≥ autofix.severity **and** confidence ≥ autofix.confidence | fix automatically: one commit per finding, then reply "fixed in `abc123`" |
| confidence < ask_below_confidence | post it as a question |
| otherwise | post it as a review comment and wait for a reply |

## Flows

### Review
Triggered when a PR is opened, made ready for review, or gets new commits from someone other than the app.
- Claude reviews the diff with the whole repo as context. At tier 1 and above, it can run the tests or the app to confirm a suspicion.
- It returns structured findings: `{file, line, severity, confidence, category, title, body, proposed_fix}`.
- The control plane posts them as one GitHub review with inline comments, each carrying a hidden `<!-- reviewer:finding=<id> -->` marker, plus a check run.
- Learned suppressions (findings dismissed earlier in this repo) and `review.instructions` are fed into the prompt.

### Replies
Triggered by a reply to one of our comments, or by a `/reviewer …` command in the PR conversation.
- Claude classifies the reply as **dismiss**, **fix**, **fix differently**, or **question**.
- **Dismiss:** resolve the thread and record a suppression.
- **Question:** Claude answers in the thread.
- **Fix:** one commit per finding → tests (tier 1+) → push → reply with the SHA → resolve the thread.
- Anyone without write access is answered as a question only, and their reply never causes a push.

### Automatic fixes
- After a review, findings above the threshold are fixed one at a time, **one commit per finding**.
- At tier 1+, tests run after each fix. A fix that fails is dropped, and its comment says so.
- **Loop prevention:** pushes by the app don't trigger a full review, and each PR has a cap on automatic commits.

### Merge conflicts
GitHub sends no webhook when a PR becomes conflicted, so we ask:
- On a `push` to a base branch, list the open PRs targeting it and query GraphQL `mergeable` until it's computed (`CONFLICTING` means a conflict).
- Also check on PR `synchronize`, plus a periodic sweep.
- When a PR is conflicted: merge the base into the head (never a force push), Claude resolves the conflicts, and tests run at tier 1+.
- If Claude is confident, push. Otherwise comment listing the files it couldn't resolve and why.

### Preview and screenshots (tier 2)
- Playwright captures the configured routes plus the routes Claude infers from the diff, on both base and head, and pixel-diffs them.
- A sticky PR comment carries the preview URL and the web view link.

## Projections: understanding what a PR did

Modelled on GitHub Next's [Projections](https://github.com/githubnext/projections): deterministic structural views taken at base and at head, then diffed. On top we add a Claude-written walkthrough and screenshots of the running app.

### The pack interface (the extension point)

A **pack** is a directory with a `pack.yml` manifest and an extractor:

```yaml
# packs/flask-routes/pack.yml
name: flask-routes
description: Routes, view classes, decorators and base classes from a Flask app
requires: [tier>=2]                    # or tier>=0 for static extractors that only read files
options:                               # validated against what users pass in projections.use
  service: { type: string, required: true }
  app:     { type: string, required: true }
extract: python extract.py             # copied into the sandbox and run; prints Snapshot JSON to stdout
render: graph                          # table | graph | tree | image-pair
```

- **Snapshot format** (versioned, documented, and the same for every pack):
  `{"version": 1, "entities": [{"key", "kind", "label", "attrs": {...}, "edges": [{"to", "kind"}]}]}`
- **Comparator:** one generic, deterministic diff by entity key (added / removed / modified with an attribute diff / unchanged; edges too). No pack writes its own diff.
- **Renderer:** one of the generic views. No pack ships front-end code, which keeps packs safe to run and easy to write.
- **Where packs come from:**
  - built into this project's `packs/`;
  - a repo's own `.reviewer/packs/`;
  - inline in `projections.custom`.
  - A git-URL source can come later.

### Packs shipped in v1

| Pack | Tier | Kind |
|---|---|---|
| `repo_map`, `deps` (common lockfiles), `env` (env-var references), `compose` | 0 | generic, static |
| `screens`, `outbound` | 2 | generic, runtime |
| `sql-schema` (engines: `postgres`, `mysql` (covers MariaDB), `sqlite`; tables, columns, indexes, FKs, row counts, and a migration timing hook) | 2 | stack pack |
| `openapi` (any spec file or URL) | 0/2 | stack pack |
| `flask-routes`, `django-routes`, `fastapi-routes`, `express-routes` | 2 | stack packs, community-maintained after v1 |

### The walkthrough (the generative layer)

Claude gets the diff, every projection diff and the screenshot diffs, and writes a **guided tour**: ordered steps, each with an explanation and references to hunks, projection entities, screenshots and findings. The output is validated JSON, so every reference resolves to something real.

## Web view

- **Login:** through the forge plugin's OAuth (GitHub in v1). You only see repos you have access to.
- **PR page:** a walkthrough stepper on the left. Selecting a step lights up, on the right:
  - the related projection entities;
  - the code hunks;
  - before/after screenshots, with a slider and a diff overlay;
  - findings, with a reply box that posts to GitHub.
- **Tabs:** every projection, every finding, the activity timeline with logs, and the live preview.
- **Repo settings:** variable sets, thresholds, snapshot status and a "rebuild now" button, and enabled packs.
- **Admin:** the setup wizard, the Claude credential, the Railway token, live sandboxes (with a kill button), and usage/cost per repo.

## Data model (SQLite)

- `installations`, `repos` (cached config)
- `variable_sets`, `variables` (key, encrypted value, secret flag, target, scope)
- `snapshots` (repo, provider ref, cache key, base SHA, status, built_at, size)
- `pull_requests`, `runs` (kind, sandbox ref, status, logs pointer, usage)
- `findings`, `suppressions`
- `projection_snapshots` (pack, commit SHA, bucket key), `projection_diffs`
- `walkthroughs`, `screenshots`
- `jobs`, `webhook_deliveries`

## v1 forge plugin: GitHub App (created by the setup wizard via the App Manifest flow)

- **Permissions:** Contents (read/write), Pull requests (read/write), Issues (read/write), Checks (read/write), Metadata (read). User-to-server OAuth for the web view.
- **Events:** `pull_request`, `pull_request_review_comment`, `pull_request_review`, `issue_comment`, `push`.
- **Private App:** it can only be installed on the account that owns it. Making it public would let strangers install it and spend your Claude credit, so covering several orgs needs an allow-list first.
- **Findings off the diff:** GitHub rejects a whole review if one comment is on a line outside the diff. Those findings go on the file instead, or into the conversation if the PR doesn't touch the file.
- **Pushing:** patches are applied straight to git's index in a temporary bare clone, so PR content is never checked out in the control plane. Pushes to forks aren't possible for an App; those PRs get comments only.
- **Merge commits:** a `git format-patch` patch can't represent one, so the conflict flow (milestone 5) needs another way to hand its commit over, such as a git bundle.

## Repository layout

```
reviewer/
  src/reviewer/
    web/            FastAPI app, templates, setup wizard
    github/         webhook handling, API client, review posting
    jobs/           queue + workers
    plugins/        interfaces (Forge, SandboxProvider, Agent, ArtifactStore), loader, JSON-RPC proxy, fakes
    prompts/        agent-neutral task prompts + output schemas
    projections/    snapshot schema, comparator, pack loader, walkthrough
    secrets/        encryption, redaction
  plugins/
    forge-github/       Python  (githubkit, App Manifest setup, check runs, thread resolution)
    agent-claude/       Python  (claude -p runner in the sandbox, claude-agent-sdk for complete())
    store-s3/           Python
    sandbox-railway/    TypeScript (Railway sandbox SDK, JSON-RPC over stdio)
  tests/conformance/    one suite per plugin kind
  packs/            built-in packs
  stubs/            stub catalog (mailpit, minio, wiremock)
  examples/
    todo-compose/   small Flask + Postgres + Redis app used for CI and e2e tests
  deploy/
    railway/        railway.ts (IaC), install.sh
  docs/             install guide, config reference, writing a pack, writing a plugin
  Dockerfile · LICENSE (MIT)
```

## Milestones

0. **Spike on Railway Sandboxes:** in TypeScript on Railway's sandbox SDK (the start of `plugins/sandbox-railway`), run the test matrix in [sandbox-providers.md](sandbox-providers.md) on `examples/todo-compose`:
   - setup → `before_snapshot` → checkpoint → boot 3 from it → confirm Docker volumes survived;
   - start → ready → public URL → Playwright → `claude -p`;
   - the `docker exec` / healthcheck bug, and whether the mitigations work if it's still open;
   - nftables egress blocking inside the VM.

   Then repeat on one heavy real-world app (yours: 3× MariaDB with a slow import) as a stress test. That is a test case, not a feature.
1. **Skeleton + plugin system + install:**
   - FastAPI, SQLite/Alembic, job queue;
   - the plugin interfaces, the entry-point loader, the JSON-RPC proxy, fakes and conformance suites;
   - the GitHub plugin (Manifest wizard), the Railway sandbox plugin wired through JSON-RPC, and the Claude plugin;
   - `deploy/railway/railway.ts` + `install.sh`.

   Confirm image vs. GitHub source, and whether a template / Deploy button can come from IaC.
2. **Tier 0 review:** sandbox checkout → findings → inline comments + check run.
3. **Replies + fixes:** classify, fix on request, extract commits and push.
4. **Tier 1:** `.reviewer.yml` loading, variables + secrets, snapshot build and cache, tests in the fix loop, automatic fixes.
5. **Merge conflicts.**
6. **Tier 2:** start/ready, preview, externals (proxy + stubs), screenshots.
7. **Projections:** snapshot format, comparator, pack loader, the generic packs, `sql-schema`, `openapi`, `flask-routes`.
8. **Walkthrough + web view.**
9. **Open-source launch:** docs (install, config reference, writing a pack, writing a plugin), `/reviewer init`, CI on the example app (running real Railway sandboxes), versioned releases, the Deploy on Railway button if templates allow it.

## Decided

- **License:** MIT.
- **Everything platform-facing is a plugin** (forge, sandbox, agent, storage, deployment). v1 ships GitHub, Railway Sandboxes, Claude Code, S3 (Railway bucket) and a Railway deployment.
- **Anything talking to Railway is TypeScript:** the IaC (`railway.ts`, GA) and the sandbox plugin (Railway's TS SDK, out-of-process over JSON-RPC). The core and the other plugins are Python.

## Open questions

- Project name.
- Pack trust: built-in and repo-local packs run inside the sandbox, so they're as trusted as the PR code. Do we want third-party packs from git URLs in v1, or later?
- Which plugins come next once v1 is out: GitLab (forge), Codex / OpenCode (agent; both are preinstalled in Railway's sandbox image, so they're cheap to add), Fly Sprites (sandbox)?
