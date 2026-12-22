# PR Reviewer

A self-hosted pull request reviewer driven by a coding agent. Everything platform-facing is a plugin:

- **forge:** the code host;
- **sandbox:** where PR code runs;
- **agent:** the coding agent;
- **store:** where artifacts go.

v1 targets GitHub, Railway Sandboxes and Claude Code. See [docs/PLAN.md](docs/PLAN.md) for the design and roadmap.

**Status:** early. The core skeleton and plugin system exist. The Railway sandbox backend works and passes the conformance suite on real sandboxes. The GitHub plugin and the setup wizard work, and the plugin passes its suite on real GitHub. The Claude plugin runs Claude Code in a sandbox. Reviews work end to end, with settings per repository in a web UI. It deploys to Railway. Replies work too: it answers, dismisses or fixes. It can fix what it is sure about without being asked, and resolve merge conflicts. It can run the app under review, to test fixes and to show what changes on its pages. `/reviewer init` writes the file that says how that app runs. Previews to click around in come next.

## Layout

```
src/pr_reviewer/
  domain.py, events.py   normalized types shared by core and plugins
  plugins/               interfaces, capabilities, loader, JSON-RPC bridge, fakes
  db/                    SQLite (WAL) + Alembic migrations
  jobs.py                durable job queue on SQLite
  review.py              the review flow; replies.py, fixes.py and conflicts.py act on it
  repo_config.py         `.reviewer.yml`; environment.py sets the app up and starts it
  app_check.py           screenshots before and after; explain.py explains and explores
  reports.py             what the report page shows; projections.py reads the structure
  app.py                 FastAPI control plane (webhooks, health)
  review_settings.py     which repositories to review and how, and skills
  web/                   settings pages and setup wizard; plugin_settings.py encrypts secrets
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

Open the sign-in link printed in the log, go to **Connections** and create the GitHub App there. Its private key goes straight into the reviewer's database, encrypted. On a public address, set `PUBLIC_URL` so that GitHub can send webhooks. An App created from a local address has no webhook.

### Choosing what gets reviewed

No repository is reviewed until you switch it on, even if the GitHub App has access to the whole organization. The web UI has these pages:

- **Repositories:** switch each one on or off. Open one to give it its own settings.
- **Defaults:** how picky to be (only serious problems, balanced, everything), what to look for (bugs, security, performance, tests, maintainability, style, docs), and your own instructions. A repository can override the first two, and add to the instructions or replace them.
- **Skills:** longer instructions that the agent loads when a change calls for them. Write one there, or upload a `SKILL.md` or a zip of one or more skill folders, scripts and other files included. Switch each on or off per repository.

Your sign-in lasts 30 days. Changing `SETUP_TOKEN` signs everyone out. Anyone with the token can change every setting.

### How thorough it is

One look at a change never finds everything, so each review looks again, up to three times, until a look finds nothing new worth showing. Reviews use Claude Opus 5.6 unless you choose another model under **Connections**. The report says which model did the latest review, and its log says it for each one. On a small pull request a review takes one to three minutes and uses $0.40 to $1.00 worth of tokens at API prices. A smaller model such as `sonnet` costs about half, and misses a little more.

### Replying to a comment

Reply in the comment's thread, in your own words:

- **Ask or argue:** it looks at the code again and answers.
- **Dismiss:** say why it doesn't apply. The thread is resolved, and later reviews in the repository take the reason into account. The repository's page lists what it has learned, and lets you make it forget.
- **Fix:** "yes, fix it", or say how. It pushes one commit to the pull request's branch and resolves the thread. This doesn't work for forks.

Only people who can push to the repository can dismiss findings or ask for fixes. When a later push solves a finding, the next review resolves its thread. The check on the pull request passes once no finding is open.

### Letting it push by itself

Both of these are off until you switch them on, under Defaults or per repository:

- **Fix without being asked:** after a review, it fixes the findings it is sure about (confidence 85 or more), one commit each, in a single push. You choose between all of them and only the serious ones. If the fix is a matter of choice, it asks instead. It stops after 20 automatic fixes on a pull request.
- **Resolve merge conflicts:** when a push makes a pull request conflict, it merges the base branch into the pull request's branch and resolves the conflicts. If it isn't sure, it comments with what has to be decided, and doesn't try again until the branch changes.

It never force-pushes. If a fix breaks your tests, it gets one more try with their output, and isn't pushed if they still fail.

### It reviews its own commits

Whatever it pushes gets the same review as anyone's commits: a fix you asked for, an automatic one, or a merge. That review checks that each problem is really gone and that nothing else broke, and the check on the pull request waits for it. You only hear about it if something is wrong.

What it finds in its own commits it sorts out without asking, even where you left automatic fixes off. It checks first whether the problem is real, and closes the comment with an explanation if it isn't. After three rounds in a row it stops and leaves the rest open for a person. The report isn't written again for these commits; `/reviewer review` does that.

### Running your app

With a `.reviewer.yml` in the repository, the reviewer starts the app for each pull request. You don't have to write it yourself: comment `/reviewer init` on any pull request, or press **Write the file for me** on the repository's page. The agent works out how the app runs, and the reviewer tries the result on a fresh machine. Once the app starts, it opens a pull request that adds the file and says what works. If it can't get that far, it says what is missing, for example a variable.

The file looks like this:

```yaml
environment:
  compose: docker-compose.yml     # optional: adds its logs when the app doesn't start
  env_file: .env                  # optional: write the app's variables here too
  setup:                          # slow, and the same for every pull request
    - docker compose build
    - docker compose up -d --wait db
    - docker compose run --rm web ./seed
  cache:                          # when to run setup again
    key_files: [docker-compose.yml, Dockerfile, "**/*.lock"]
    max_age: 7d
  before_snapshot: docker compose stop
  start:                          # for each pull request, on its own code
    - docker compose build
    - docker compose up -d
  ready: { url: "http://localhost:8000/healthz", timeout: 120 }
  test: docker compose run --rm --build web pytest -q
  resources: { cpu: 4, memory_gb: 8 }

preview:
  port: 8000
  screenshots:
    login: { url: /login, fill: { "[name=user]": "demo", "[name=password]": "demo" }, submit: "button" }
    routes: ["/", "/settings"]
```

Everything is optional. Commands run in the root of the checkout, in a sandbox with Docker.

- **`setup`** runs once, on the base branch, and its result is kept as a snapshot. The first pull request waits for that. When a key file changes or the snapshot gets old, a new one is made in the background. Stop databases in `before_snapshot`, so that their files are complete. If several Compose services share an image, let only one of them `build` it: Docker sometimes fails when it builds the same one twice at once.
- **`start`** runs on the pull request's code. If the app doesn't start, the pull request gets a comment that says why, and whether it starts without the change. The agent can use the running app during a review.
- **`test`** runs before a fix or a merge is pushed. If the tests fail and didn't before, nothing is pushed. It must test the code in the checkout, so if your image contains the code, build it (`--build`).
- **`screenshots`** are taken with the pull request and without it. Pages that look different are shown side by side in a comment.

GitHub has to fetch the pictures, so they need `PUBLIC_URL`, and anyone who has a picture's address can open it. The addresses are random. The pictures are kept in the `artifacts` folder next to the database. Once a day, the reviewer deletes those that a newer review has replaced, and those of pull requests that have been closed for 30 days (`KEEP_PICTURES_DAYS`). Comments on such an old pull request then show no pictures, and the report says that they were deleted.

A repository's page in the web UI shows whether setup worked, and lets you have it run again.

### Variables and secrets

Set what your app needs, such as keys for test accounts, on the repository's page under **Variables**. You can paste a `.env` file. They are encrypted with `ENCRYPTION_KEY`, and the web UI never shows a value again.

Every command in `.reviewer.yml` gets them as environment variables. If the app reads a file instead, name it as `env_file`: it is written before `setup` and again before `start`, and stays out of commits. To sign in for screenshots, use a name as the value: `fill: { "[name=password]": "$DEMO_PASSWORD" }`. Changing a variable makes a new snapshot.

**Only use test credentials.** The agent can read them, so can the code of a pull request, and they are part of the snapshot. Values of 8 characters or more are replaced by their names in comments, logs, reports and what the agent says, and a fix that would commit one isn't pushed. That catches accidents, not intent, and it can't see into pictures.

### The report

Every reviewed pull request gets one comment that links to its report:

- **The change explained:** a guided tour, step by step and next to the code it is about, with what is worth checking yourself.
- **Findings**, and what became of them.
- **How it looks:** the pages before and after.
- **Trying it out:** the agent uses the running app in a browser like a user would, and shows what it did.
- **Interface ideas** from doing that. They never become comments on the pull request.
- **Structure:** what changed in dependencies, services, environment variables, routes and tables.
- **What I did:** everything the reviewer did, with times.

The explanation and the browser session are extra agent runs, and start after the review. Switch each off under **Report**, in Defaults or per repository. A fix that the reviewer pushes doesn't make a new report: the page says which commit each part is about.

To act on it, tick findings, problems and ideas. If you can push to the repository, **Have the reviewer fix this** makes a commit for each. **Try it out again** repeats the browser session. The answers land on the pull request. The page keeps itself up to date while you read, and says so when something is done.

**Copy for your coding agent** gives you a prompt to paste into Claude Code, Codex or another agent. It has an address where the agent reads what you ticked, or everything that is open, as Markdown. **Whoever has that address can read those parts of the report** for 7 days, for as long as you can read the repository. It can't change anything.

The report shows code, so people sign in with GitHub to read it, and need read access to the repository there. Whoever is signed in to the web UI can read every report. A GitHub App that you create under **Connections** is ready for this. For one that you made yourself or before this existed, add `<PUBLIC_URL>/auth/callback` as a callback URL in the App's settings on GitHub, and set its client ID and secret.

Without a client ID and secret there is no sign-in: **anyone with the address can then read the report.** The address is random and only posted on the pull request. The pictures always work that way, because GitHub shows them in comments.

Dependencies, services and environment variables are read from the files of any repository. For more, add to `.reviewer.yml`:

```yaml
projections:
  sql-schema: { engine: mysql, command: docker compose exec -T db mariadb -N -B -uapp -papp app }
  flask-routes: { command: docker compose run --rm -T web flask routes }
  custom:
    - { name: Feature flags, command: docker compose run --rm -T web ./flags --json }
```

`sql-schema` also takes `postgres`, with a command such as `psql -At -F "$(printf '\t')" …`. It gets SQL on stdin and must print rows with tabs between the columns. A custom command prints `{"entities": [{"key": "new-checkout", "attrs": {"default": "off"}}]}`. All of them run on the code before and after, and the report shows the differences.

### Commands

Comment on the pull request itself. You need push access to the repository.

| Command | What it does |
|---|---|
| `/reviewer review` | review the current commit again |
| `/reviewer fix` | fix the open findings, at most 10 at a time |
| `/reviewer fix T1 I2 [note]` | fix what has these names on the report: findings (`F1`), problems from trying out the app (`T1`) and interface ideas (`I2`) |
| `/reviewer fix problems` | fix all that went wrong when it tried out the app; `ideas` works too |
| `/reviewer fix <what to do>` | do something else, in your own words |
| `/reviewer try [what to look at]` | try out the app again, and update the report |
| `/reviewer init` | write a `.reviewer.yml`, try it out, and propose it in a pull request |
| `/reviewer resolve [how]` | resolve merge conflicts, with a hint if you like |

A command goes on one line. The reviewer reacts with 👀 as soon as it sees it. When fixes or a new try are done, it answers with what it did, and with the commit of each fix.

### Reviewing a pull request by hand

Set `SANDBOX=railway` and `AGENT=claude` too, and fill in both under **Connections**. Then:

```sh
uv run pr-reviewer review owner/name#123
```

This works for repositories that are switched off too. A deployment that gets webhooks reviews by itself: new and updated pull requests in the repositories that are switched on, and when someone with write access comments `/reviewer review`. It skips drafts.

### Live tests

The GitHub live tests use that App on a throwaway repository: `PR_REVIEWER_TEST_GITHUB_REPO=owner/name uv run pytest plugins/forge-github`.

## Security: only use it on repositories you trust

The reviewer trusts everyone who can open a pull request. In the sandbox, the agent follows the repository's own instructions, hooks and MCP servers, can run any command, and has your Claude credential in its environment. A malicious pull request could therefore steal that credential or use it up. Code runs only in the sandbox, which has a read-only token for that one repository and never the GitHub App's key.

So install it on your own or your team's repositories, not on public ones that take pull requests from strangers.

## Plugins

Choose one plugin per kind with `FORGE`, `SANDBOX`, `AGENT` and `STORE`. Each value is either:
- a registered entry-point name (`fake`, `railway`, …), or
- `exec:<command>` for an out-of-process plugin speaking the JSON-RPC protocol described in `src/pr_reviewer/plugins/external.py`.

Plugin options come from the Connections page at `/setup`. `PLUGIN_<KIND>_<OPTION>` env vars override them.

Python plugins register under the entry-point groups `pr_reviewer.forges`, `pr_reviewer.sandboxes`, `pr_reviewer.agents` and `pr_reviewer.stores`. To check a plugin, subclass the matching suite in `tests/conformance`.

## License

MIT
