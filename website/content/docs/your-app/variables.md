---
title: Variables and secrets
description: Give your app the keys and passwords it needs to run in a sandbox.
weight: 1
---

Open the repository in the reviewer and go to **Variables**. Enter one `NAME=value` per line, or paste a whole `.env` file.

{{< pic name="repo-variables" alt="The Variables page of a repository, with a field for NAME=value lines" >}}

They are stored encrypted, and the web UI never shows a value again. A changed variable makes a new [snapshot](../#slow-setup-once).

{{< callout type="warning" >}}
**Only use test credentials.** The agent can read them, so can the code of a pull request, and they are part of the snapshot.
{{< /callout >}}

## How your app gets them

Every command in `.reviewer.yml` has them as environment variables. If your app reads a file, name it:

```yaml {filename=".reviewer.yml"}
environment:
  env_file: .env
```

The reviewer writes that file before `setup` and again before `start`, and keeps it out of commits. It can't be a file that is in the repository.

## Signing in for pictures

Use a variable's name as the value:

```yaml {filename=".reviewer.yml"}
preview:
  port: 8000
  screenshots:
    login:
      url: /login
      fill: { "[name=user]": demo, "[name=password]": "$DEMO_PASSWORD" }
      submit: button
```

## What keeps them from leaking

Values of 8 characters or more are replaced by their names in comments, logs, reports and what the agent says. A fix that would commit one isn't pushed.

That catches accidents, not intent, and it can't see into pictures. So it doesn't make real credentials safe to use.
