"""`.reviewer.yml`: how a repository says that its app is built, started, tested and shown."""

from __future__ import annotations

import hashlib
import re
from datetime import timedelta
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, field_validator

from reviewbyrobot.domain import Resources

FILE = ".reviewer.yml"
_UNITS = {"m": "minutes", "h": "hours", "d": "days"}


class InvalidConfig(Exception):
    pass


def _listed(value: Any) -> Any:
    return [value] if isinstance(value, str) else value


def _duration(value: Any) -> Any:
    if isinstance(value, str) and (match := re.fullmatch(r"(\d+)([mhd])", value)):
        return timedelta(**{_UNITS[match[2]]: int(match[1])})
    raise ValueError("expected a number of minutes, hours or days, such as 30m, 12h or 7d")


Commands = Annotated[list[str], BeforeValidator(_listed)]


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo should not go unnoticed


class Cache(_Section):
    key_files: Commands = []
    max_age: Annotated[timedelta, BeforeValidator(_duration)] = timedelta(days=7)


class Ready(_Section):
    url: str
    timeout: int = Field(default=120, ge=1, le=1800)


class Environment(_Section):
    compose: str | None = None
    env_file: str | None = None  # where the app expects its variables
    setup: Commands = []  # slow and the same for every pull request, so its result is kept
    cache: Cache = Cache()
    before_snapshot: Commands = []
    start: Commands = []
    ready: Ready | None = None
    test: str | None = None
    resources: Resources = Resources()

    @field_validator("env_file")
    @classmethod
    def _inside(cls, path: str | None) -> str | None:
        if path and (not re.fullmatch(r"[\w.-]+(/[\w.-]+)*", path) or ".." in path.split("/")):
            raise ValueError("expected a path in the repository, such as .env")
        return path


class Login(_Section):
    url: str
    fill: dict[str, str] = {}
    submit: str


class Screenshots(_Section):
    login: Login | None = None
    routes: Annotated[list[str], Field(max_length=20)] = []


class Preview(_Section):
    port: int = Field(ge=1, le=65535)
    about: str = Field(default="", max_length=4000)  # for agents, such as which apps there are
    screenshots: Screenshots = Screenshots()


class SqlSchema(_Section):
    engine: Literal["mysql", "postgres"]  # mysql includes MariaDB
    command: str  # reads SQL from stdin, prints rows with tabs between the columns


class FlaskRoutes(_Section):
    command: str  # runs `flask routes`


class CustomProjection(_Section):
    name: str = Field(max_length=60)
    command: str  # prints {"entities": [{"key": "...", "attrs": {"name": "value"}}]}


class Projections(_Section):
    sql_schema: SqlSchema | None = Field(default=None, alias="sql-schema")
    flask_routes: FlaskRoutes | None = Field(default=None, alias="flask-routes")
    custom: list[CustomProjection] = []


class RepoConfig(BaseModel):
    """Top-level sections that we don't know are left alone, so that older reviewers can read
    newer files."""

    environment: Environment | None = None
    preview: Preview | None = None
    projections: Projections = Projections()

    @property
    def app(self) -> Environment | None:
        """How to run the app, if there is anything to run."""
        env = self.environment
        return env if env and (env.setup or env.start or env.test) else None

    @property
    def routes(self) -> list[str]:
        return self.preview.screenshots.routes if self.preview else []


def parse(text: str) -> RepoConfig:
    try:
        return RepoConfig.model_validate(yaml.safe_load(text) or {})
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in e['loc']) or 'the file'}: {e['msg']}"
            for e in exc.errors()
        )
        raise InvalidConfig(problems) from exc
    except yaml.YAMLError as exc:
        raise InvalidConfig(str(exc)) from exc


def cache_key(env: Environment, tree: str, variables: str = "") -> str:
    """Identifies what a snapshot is made from. `tree` is the output of `git ls-tree -r`, and
    `variables` changes when those do."""
    digest = hashlib.sha256(repr((env.setup, env.before_snapshot)).encode() + variables.encode())
    for line in tree.splitlines():
        about, _, path = line.partition("\t")
        if any(PurePosixPath(path).full_match(pattern) for pattern in env.cache.key_files):
            digest.update(f"{about.split()[2]} {path}\n".encode())
    return digest.hexdigest()[:32]
