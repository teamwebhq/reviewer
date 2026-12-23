---
title: Running your app
description: Tell the reviewer how your app starts, and it tests its fixes, takes pictures and tries the change out.
weight: 4
---

With a file called `.reviewer.yml` in the repository, the reviewer starts your app for each pull request. That is what gives you:

- **fixes that are tested** with your own tests before they are pushed;
- **pictures** of the pages that a change makes look different;
- **a browser session**, in which the agent uses the change like a user would;
- **better reviews**, because the agent can check a suspicion on the running app.

Each sandbox has Docker and Docker Compose, so an app with several containers is fine.

## Have the file written for you

{{% steps %}}

### Ask for it

Comment on any pull request:

```text
/reviewer init
```

Or open the repository in the reviewer, and press **Write the file for me** under **Running the app**.

### Wait

The agent works out how your app runs and writes the file. The reviewer then tries it on a fresh machine, and has the agent repair what goes wrong, up to three times. A simple app takes about half an hour, a complicated one can take several hours.

**Running the app** on the repository's page shows what it is doing and what went wrong so far. The agent gets 90 minutes for each try. When they are up, the file is tried as it stands. If no pull request comes of it, the page shows the last file, so that you can finish it. Press **Stop** there if you would rather write the file yourself.

The agent only has what is in the repository and the [variables](variables/) you gave it. If your app needs something else, such as a database dump, write the file yourself.

### Merge the pull request

Once the app starts, the reviewer opens a pull request that adds the file and says what works. If it can't get that far, it says what is missing, for example a [variable](variables/).

{{% /steps %}}

## Or write it yourself

This is a file for a web app with a database in Docker Compose:

```yaml {filename=".reviewer.yml"}
environment:
  compose: docker-compose.yml
  setup:                     # slow, and the same for every pull request
    - docker compose build
    - docker compose up -d --wait db
    - docker compose run --rm web ./seed
  cache:                     # when to run setup again
    key_files: [docker-compose.yml, Dockerfile, "**/*.lock"]
    max_age: 7d
  before_snapshot: docker compose stop
  start:                     # for each pull request, on its own code
    - docker compose build
    - docker compose up -d
  ready: { url: "http://localhost:8000/healthz", timeout: 120 }
  test: docker compose run --rm --build web pytest -q
  resources: { cpu: 4, memory_gb: 8 }

preview:
  port: 8000
  screenshots:
    login: { url: /login, fill: { "[name=user]": demo, "[name=password]": demo }, submit: button }
    routes: ["/", "/settings"]
```

Everything is optional. [`.reviewer.yml`](../reference/reviewer-yml/) explains each setting.

## Slow setup, once

Builds and seeding a database can take many minutes. So `setup` runs once, on the base branch, and the reviewer keeps a snapshot of the whole machine. Each pull request starts from that.

{{< snapshot >}}

The first pull request waits for the snapshot. Later, when a key file changes or the snapshot gets old, a new one is made in the background, and the old one stays in use until then.

Stop your databases in `before_snapshot`, so that their files are complete.

The repository's page shows whether setup worked. You can have it run again there.

{{< pic name="repo-app" alt="Running the app on a repository's page: set up and ready to start, made 5 hours ago in 274 seconds" >}}

## Pictures of your pages

List pages under `preview.screenshots.routes`. The reviewer opens each with and without the change. Pages that look different are shown side by side in a comment and on the report.

If people have to sign in, say how under `login`. Use a test account, and put its password in a [variable](variables/).

## Several apps in one repository

Start all of them in `start`. `preview.port` is the one that people use most. Describe the others under `preview.about`, which every agent gets to read, also the one that tries the app out in a browser:

```yaml {filename=".reviewer.yml"}
preview:
  port: 8000
  about: |
    Two apps run here. The admin is at http://localhost:8000, signed in as demo.
    The shop is at http://localhost:8001. It gets its products from the admin's API,
    so a change to that API can break the shop.
  screenshots:
    routes: ["/", "http://localhost:8001/products"]
```

For `ready.url`, take a page that needs all of them. The sign-in under `login` is only for the app on `preview.port`.

## When the app doesn't start

The pull request gets a comment that says why, with the end of the output, and whether the app starts without the change. The review goes on without the app.
