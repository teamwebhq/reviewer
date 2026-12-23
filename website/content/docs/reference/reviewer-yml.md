---
title: .reviewer.yml
description: Every setting in the file that tells the reviewer how your app is set up, started, tested and shown.
weight: 2
---

The file belongs in the root of the repository. Everything in it is optional. Commands run in the root of the checkout, in a sandbox with Docker. Where a list of commands is expected, one command is fine too.

An unknown name in one of these sections is an error, so that a typo doesn't go unnoticed.

[Running your app](../../your-app/) has a complete example.

## environment

| Setting | What it is | Default |
|---|---|---|
| `compose` | your Compose file. If the app doesn't start, the logs of its services are shown | |
| `env_file` | write the app's [variables](../../your-app/variables/) to this file too | |
| `setup` | commands that are slow and the same for every pull request. They run on the base branch, and the result is kept as a snapshot. At most 1 hour | |
| `cache.key_files` | run `setup` again when one of these files changes. Patterns such as `**/*.lock` work | |
| `cache.max_age` | run it again when the snapshot is this old: a number with `m`, `h` or `d` | `7d` |
| `before_snapshot` | commands that run before the snapshot is taken. Stop databases here | |
| `start` | commands that start the app on the pull request's code. At most 20 minutes | |
| `ready.url` | the app has started when this address answers | |
| `ready.timeout` | how many seconds to wait for that, up to 1800 | `120` |
| `test` | one command that runs all the tests. It runs before a merge is pushed. For a fix, the agent works out from it how to run only the tests that matter. At most 30 minutes | |
| `resources.cpu` | virtual CPUs of the sandbox | `2` |
| `resources.memory_gb` | its memory | `4` |

Two things to watch:

- **`test` must test the code in the checkout.** If your image contains the code, build it as part of the command, for example with `docker compose run --build`.
- **Build an image only once.** If several Compose services share one, let only one of them `build` it. Docker sometimes fails when it builds the same image twice at once.

If the tests fail without a merge too, they don't stop the reviewer from pushing it. If they don't finish in time, they do.

## preview

| Setting | What it is |
|---|---|
| `port` | where the app listens. Required in this section |
| `screenshots.routes` | up to 20 paths to take pictures of |
| `screenshots.login.url` | the page to sign in on |
| `screenshots.login.fill` | what to enter: CSS selectors with their values. `$NAME` uses a variable |
| `screenshots.login.submit` | the CSS selector of the button to press |

## projections

| Setting | What it is |
|---|---|
| `sql-schema` | `engine` (`mysql` or `postgres`) and a `command` that takes SQL |
| `flask-routes` | a `command` that runs `flask routes` |
| `custom` | a list, each with a `name` and a `command` that prints JSON |

See [Routes, tables and more](../../your-app/projections/).
