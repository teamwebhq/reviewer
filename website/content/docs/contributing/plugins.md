---
title: Plugins
description: Replace the code host, the sandbox, the agent or the storage with one of your own.
weight: 1
---

Everything that talks to a platform is a plugin. The core never asks which one it has, only what it can do.

| Kind | What it does | Included |
|---|---|---|
| **forge** | the code host: pull requests, comments, checks, pushes | `github` |
| **sandbox** | starts machines and runs commands in them | `railway` |
| **agent** | the coding agent | `claude` |
| **store** | keeps pictures | `disk` |

Choose one of each with `FORGE`, `SANDBOX`, `AGENT` and `STORE`.

## In Python

Implement the interface from [`plugins/interfaces.py`](https://github.com/teamwebhq/reviewer/blob/main/src/reviewbyrobot/plugins/interfaces.py), and register the class as an entry point of your package:

```toml {filename="pyproject.toml"}
[project.entry-points."reviewbyrobot.forges"]
gitea = "my_package:GiteaForge"
```

The groups are `reviewbyrobot.forges`, `reviewbyrobot.sandboxes`, `reviewbyrobot.agents` and `reviewbyrobot.stores`. Install the package next to the reviewer, and set `FORGE=gitea`.

## In another language

A sandbox plugin can also be a program of its own, which speaks JSON-RPC on its standard input and output:

```sh
SANDBOX="exec:node /plugins/my-sandbox/main.js"
```

[`plugins/external.py`](https://github.com/teamwebhq/reviewer/blob/main/src/reviewbyrobot/plugins/external.py) describes the protocol. The Railway plugin works this way, in TypeScript.

## A form for its settings

A plugin says which settings it needs, and **Connections** shows a form for them. The values arrive as options when the plugin starts.

## Check it

Each kind has a suite of tests that every plugin has to pass, in [`tests/conformance`](https://github.com/teamwebhq/reviewer/tree/main/tests/conformance). Subclass the one for your kind:

```python
class TestMySandbox(SandboxConformance):
    @pytest.fixture
    async def provider(self):
        provider = await load("sandbox", "my-sandbox", {...})
        yield provider
        await provider.aclose()
```

There are suites for forges, sandboxes and agents.
