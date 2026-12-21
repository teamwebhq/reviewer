"""Projections: what a change does to the structure of an app, such as its routes or its tables.

Each one is read twice, before and after, as a list of entities. A generic comparison then says
what was added, removed or changed. Nothing here is a model's opinion.
"""

from __future__ import annotations

import json
import logging
import re
import shlex
import tomllib
from collections.abc import Awaitable, Callable
from pathlib import PurePosixPath
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError

from pr_reviewer.environment import App
from pr_reviewer.workspace import WORKDIR, CommandFailed, Workspace

log = logging.getLogger(__name__)
MAX_FILES = 40  # of each kind that is read


class Entity(BaseModel):
    key: str
    attrs: dict[str, str] = {}


class Snapshot(BaseModel):
    entities: list[Entity]


Structure = dict[str, list[Entity] | str]  # by projection: what it has, or why that is unknown

# --- From files, which works for every repository ----------------------------------------


def dependencies(path: str, text: str) -> list[Entity]:
    found: dict[str, str] = {}
    name = PurePosixPath(path).name
    if name == "package.json":
        data = json.loads(text)
        for group in ("dependencies", "devDependencies"):
            found |= {str(k): str(v) for k, v in (data.get(group) or {}).items()}
    else:
        if name == "pyproject.toml":
            lines = tomllib.loads(text).get("project", {}).get("dependencies", [])
        else:
            lines = text.splitlines()
        for line in lines:
            line = line.split(" #")[0].split(";")[0].strip().rstrip("\\").strip()
            if match := re.match(r"([A-Za-z0-9][\w.-]*)(\[[^]]*\])?\s*(.*)", line):
                found[match[1].lower()] = match[3] or "any version"
    return [Entity(key=f"{k} ({path})", attrs={"version": v}) for k, v in found.items()]


def _flat(about: dict[Any, Any], prefix: str = "") -> dict[str, str]:
    """Nested settings each under their own name, so that a change shows only what changed."""
    result: dict[str, str] = {}
    for name, value in about.items():
        if isinstance(value, dict) and value:
            result |= _flat(value, f"{prefix}{name} ")
        else:
            shown = value if isinstance(value, str) else json.dumps(value, default=str)
            result[f"{prefix}{name}"] = shown
    return result


def compose_services(path: str, text: str) -> list[Entity]:
    data = yaml.safe_load(text)
    services = data.get("services") if isinstance(data, dict) else None
    return [
        Entity(
            key=f"{name} ({path})",
            attrs=_flat(about or {}),
        )
        for name, about in (services or {}).items()
    ]


_FILES: dict[str, tuple[re.Pattern[str], Callable[[str, str], list[Entity]]]] = {
    "Dependencies": (
        re.compile(r"(^|/)(requirements[\w.-]*\.(txt|in)|pyproject\.toml|package\.json)$"),
        dependencies,
    ),
    "Services": (re.compile(r"(^|/)(docker-)?compose[\w.-]*\.ya?ml$"), compose_services),
}
_ENV = (
    r"(environ(\.get)?[[(]|getenv\(|process\.env\.|ENV\[|ENV\.fetch\()"
    r"[\"']?[A-Z][A-Z0-9_]+"
)


async def _static(space: Workspace, commit: str) -> Structure:
    listed = await space.execute(f"cd {WORKDIR} && git ls-tree -r --name-only -z {commit}")
    paths = listed.stdout.split("\0")
    result: Structure = {}
    for title, (pattern, read) in _FILES.items():
        entities: list[Entity] = []
        for path in [p for p in paths if pattern.search(p)][:MAX_FILES]:
            shown = await space.show(commit, path)
            try:
                entities += read(path, shown)
            except (ValueError, yaml.YAMLError, AttributeError, TypeError) as exc:
                log.info("could not read %s: %s", path, exc)
        result[title] = entities
    found = await space.execute(
        f"cd {WORKDIR} && {{ git grep -hoE {shlex.quote(_ENV)} {commit} -- || true; }}"
    )
    names = {re.split(r"[^A-Z0-9_]", line)[-1] for line in found.stdout.splitlines()}
    result["Environment variables"] = [Entity(key=name) for name in sorted(names) if name]
    return result


# --- From the running app ----------------------------------------------------------------

_COLUMNS = {
    "mysql": """SELECT table_name, column_name, CONCAT(column_type,
 IF(is_nullable = 'YES', ', nullable', ''), IF(column_key = 'PRI', ', primary key', ''))
 FROM information_schema.columns WHERE table_schema = DATABASE()
 ORDER BY table_name, ordinal_position;
SELECT table_name, CONCAT('index ', index_name),
 CONCAT(GROUP_CONCAT(column_name ORDER BY seq_in_index), IF(non_unique, '', ', unique'))
 FROM information_schema.statistics WHERE table_schema = DATABASE()
 GROUP BY table_name, index_name, non_unique;
""",
    "postgres": """SELECT table_name, column_name, data_type ||
 CASE WHEN is_nullable = 'YES' THEN ', nullable' ELSE '' END
 FROM information_schema.columns
 WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
 ORDER BY table_name, ordinal_position;
SELECT tablename, 'index ' || indexname, regexp_replace(indexdef, '^.* USING ', '')
 FROM pg_indexes WHERE schemaname NOT IN ('pg_catalog', 'information_schema');
""",
}


async def _tables(space: Workspace, engine: str, command: str) -> list[Entity]:
    await space.write_file("schema.sql", _COLUMNS[engine].encode())
    done = await space.execute(f"cd {WORKDIR} && {command} <../schema.sql")
    tables: dict[str, dict[str, str]] = {}
    for line in done.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            tables.setdefault(parts[0], {})[parts[1]] = parts[2]
    if not tables:
        raise ValueError("the command printed no tables, as three tab-separated columns")
    return [Entity(key=name, attrs=attrs) for name, attrs in tables.items()]


def flask_routes(output: str) -> list[Entity]:
    lines = output.splitlines()
    rulers = [n for n, line in enumerate(lines) if re.fullmatch(r"-+(\s+-+)+\s*", line)]
    if not rulers:
        raise ValueError("that isn't what `flask routes` prints")
    header = re.split(r"\s{2,}", lines[rulers[0] - 1].strip().lower())
    routes: dict[str, Entity] = {}
    for line in lines[rulers[0] + 1 :]:
        about = dict(zip(header, re.split(r"\s{2,}", line.strip()), strict=False))
        if "rule" in about:
            attrs = {"methods": about.get("methods", ""), "endpoint": about.get("endpoint", "")}
            key = about["rule"]
            if key in routes:  # one view for each method
                key += f" ({attrs['methods']})"
            routes[key] = Entity(key=key, attrs=attrs)
    return list(routes.values())


async def _runtime(app: App) -> Structure:
    wanted, space = app.config.projections, app.space
    jobs: dict[str, Callable[[], Awaitable[list[Entity]]]] = {}
    if schema := wanted.sql_schema:
        jobs["Database tables"] = lambda: _tables(space, schema.engine, schema.command)
    if routes := wanted.flask_routes:

        async def read_routes() -> list[Entity]:
            done = await space.execute(f"cd {WORKDIR} && {routes.command}")
            return flask_routes(done.stdout)

        jobs["Routes"] = read_routes
    for custom in wanted.custom:

        async def read_custom(command: str = custom.command) -> list[Entity]:
            done = await space.execute(f"cd {WORKDIR} && {command}")
            return Snapshot.model_validate_json(done.stdout).entities

        jobs[custom.name] = read_custom
    result: Structure = {}
    for title, job in jobs.items():
        if not app.running:
            result[title] = "the app wasn't running"
            continue
        try:
            result[title] = await job()
        except (CommandFailed, ValidationError, ValueError) as exc:
            log.warning("projection %s failed: %s", title, exc)
            result[title] = str(exc)[:500]
    return result


async def read(app: App, commit: str) -> Structure:
    """The structure of a commit, which must be checked out and, if possible, running."""
    return {**await _runtime(app), **await _static(app.space, commit)}


# --- Comparing ---------------------------------------------------------------------------


def compare(before: Structure, after: Structure) -> list[dict[str, Any]]:
    result = []
    for title, new in after.items():
        old = before.get(title, "it wasn't read before the change")
        if isinstance(new, str) or isinstance(old, str):
            problem = new if isinstance(new, str) else str(old)
            result.append({"title": title, "problem": problem})
            continue
        olds, news = {e.key: e.attrs for e in old}, {e.key: e.attrs for e in new}
        changed = []
        for key in news:
            if key in olds and olds[key] != news[key]:
                names = [*news[key], *(n for n in olds[key] if n not in news[key])]
                attrs = [
                    {"name": n, "before": olds[key].get(n), "after": news[key].get(n)}
                    for n in names
                    if olds[key].get(n) != news[key].get(n)
                ]
                changed.append({"key": key, "attrs": attrs})
        result.append(
            {
                "title": title,
                "added": [{"key": k, "attrs": v} for k, v in news.items() if k not in olds],
                "removed": [{"key": k} for k in olds if k not in news],
                "changed": changed,
                "same": [k for k in news if olds.get(k) == news[k]],
            }
        )
    return result


def in_words(projections: list[dict[str, Any]]) -> str:
    """The differences, for an agent."""
    lines = []
    for p in projections:
        for word in ("added", "removed"):
            lines += [
                f"- {p['title']}, {word}: {e['key']} {json.dumps(e.get('attrs') or {})}"
                for e in p.get(word, [])
            ]
        lines += [
            f"- {p['title']}, changed: {e['key']} {json.dumps(e['attrs'])}"
            for e in p.get("changed", [])
        ]
    return "\n".join(lines[:200])
