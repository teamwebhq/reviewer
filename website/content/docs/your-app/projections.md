---
title: Routes, tables and more
description: Show what a change does to your app's structure, such as its database tables and routes.
weight: 2
---

The report's **Structure** section compares lists from before and after the change. Dependencies, services and environment variables are read from the files of any repository. Add more in `.reviewer.yml`. The commands run in the sandbox, against the code before and after.

{{< pic name="report-structure" alt="The structure section, with a new database table and its columns" >}}

## Database tables

```yaml {filename=".reviewer.yml"}
projections:
  sql-schema:
    engine: mysql        # MariaDB too, or: postgres
    command: docker compose exec -T db mariadb -N -B -uapp -papp app
```

The command gets SQL on its standard input, and prints rows with tabs between the columns. For PostgreSQL that is:

```yaml {filename=".reviewer.yml"}
projections:
  sql-schema:
    engine: postgres
    command: docker compose exec -T db psql -At -F "$(printf '\t')" -U app app
```

## Flask routes

```yaml {filename=".reviewer.yml"}
projections:
  flask-routes:
    command: docker compose run --rm -T web flask routes
```

## Anything else

A command of your own can list what you like: feature flags, background jobs, permissions.

```yaml {filename=".reviewer.yml"}
projections:
  custom:
    - name: Feature flags
      command: docker compose run --rm -T web ./flags --json
```

It prints one JSON object. Each entity has a unique `key`, and `attrs` that are compared:

```json
{"entities": [{"key": "new-checkout", "attrs": {"default": "off"}}]}
```
