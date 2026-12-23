"""Running the app under review.

A repository's `.reviewer.yml` says how. Its `setup` is slow and the same for every pull request,
so it runs once, on the base branch, and a snapshot of that sandbox is where later sandboxes start.
"""

from __future__ import annotations

import asyncio
import logging
import shlex
import time
from collections import defaultdict
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.db.models import EnvironmentRow, utcnow
from reviewbyrobot.domain import PullRequest, PullRequestRef, RepoRef, Resources, SnapshotRef
from reviewbyrobot.jobs import JobQueue
from reviewbyrobot.plugin_settings import PluginSettings
from reviewbyrobot.plugins.capabilities import Capability
from reviewbyrobot.plugins.interfaces import PluginError
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.repo_config import FILE, Environment, InvalidConfig, RepoConfig, cache_key, parse
from reviewbyrobot.screenshots import install_browser
from reviewbyrobot.variables import Variables, env_file, shell_file
from reviewbyrobot.workspace import (
    WORKDIR,
    CommandFailed,
    Workspace,
    boot,
    check_out,
    destroy,
    install_agent,
)

log = logging.getLogger(__name__)
SETUP_TIMEOUT_S = 3600
START_TIMEOUT_S = 1200
TEST_TIMEOUT_S = 1800
TIMED_OUT = 124  # the exit code of a command that a sandbox plugin stopped
RETRY_FAILED_BUILD = timedelta(hours=1)
OUTPUT_TAIL = 3000
JOB = "environment"
VARIABLES = "app.env"  # next to the checkout, for the agent

# One build at a time per repository. There is one replica, so this needs no database.
_building: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


def tail(output: str, limit: int = OUTPUT_TAIL) -> str:
    output = output.strip()
    return output if len(output) <= limit else "…" + output[-limit:]


@dataclass(frozen=True)
class TestProblem:
    __test__ = False  # pytest: this isn't a test

    output: str  # the end of it
    unfinished: bool = False  # they took too long, so nobody knows whether they pass

    def __str__(self) -> str:
        if self.unfinished:
            return f"the tests didn't finish within {TEST_TIMEOUT_S // 60} minutes"
        return "the tests fail"


@dataclass
class App:
    """The app in a workspace. `problem` says why it can't run, with the end of the output."""

    space: Workspace
    config: RepoConfig = field(default_factory=RepoConfig)
    problem: str = ""
    output: str = ""
    running: bool = False
    set_up_failed: bool = False
    tests_note: str = ""  # how the last tests went, for people
    on_command: Callable[[str], None] | None = None  # hears of each before it runs

    @property
    def env(self) -> Environment | None:
        return self.config.app

    @property
    def url(self) -> str:
        return f"http://localhost:{self.config.preview.port}" if self.config.preview else ""

    async def run(self, commands: list[str], timeout_s: int) -> str | None:
        """Run commands in the checkout until one fails. Returns the one that did."""
        for command in commands:
            started = time.monotonic()
            if self.on_command:
                self.on_command(command)
            code, self.output = await self.space.attempt(command, timeout_s=timeout_s)
            log.info("%s: exit %s in %.0fs", command[:80], code, time.monotonic() - started)
            if code != 0:
                return command
        return None

    async def _write_env_file(self) -> str | None:
        """Put the variables where the app expects them, and keep that file out of commits.
        Returns what is wrong, if anything."""
        path = self.env.env_file if self.env else None
        if not path or not self.space.variables:
            return None
        line = shlex.quote(f"/{path}")
        code, _ = await self.space.attempt(
            f"if git ls-files --error-unmatch -- {path} >/dev/null 2>&1; then exit 1; fi; "
            f"grep -qxF {line} .git/info/exclude || echo {line} >>.git/info/exclude"
        )
        if code != 0:
            return f"`{path}` is a file of the repository, so it can't hold the variables"
        content = env_file(self.space.variables).encode()
        await self.space.write_file(f"{WORKDIR}/{path}", content)
        return None

    async def set_up(self) -> bool:
        assert self.env
        if problem := await self._write_env_file():
            self.fail_setup(problem, "")
            return False
        if failed := await self.run(self.env.setup, SETUP_TIMEOUT_S):
            self.fail_setup(f"`{failed}` failed during setup", self.output)
        return not failed

    def fail_setup(self, problem: str, output: str) -> None:
        self._broken(problem, output)
        self.set_up_failed = True

    async def start(self) -> bool:
        """Start the app on the code that is checked out. Repeat it after changing that."""
        env = self.env
        self.running = False
        if env is None or self.set_up_failed:
            return False
        self.problem = ""
        if problem := await self._write_env_file():  # setup may have made it from an example
            return self._broken(problem, "")
        if failed := await self.run(env.start, START_TIMEOUT_S):
            return self._broken(f"`{failed}` failed", self.output)
        if env.ready:
            url = shlex.quote(env.ready.url)
            # Each try gets a time limit: a port can accept connections before the app answers.
            limit = env.ready.timeout
            wait = (
                f"until curl -fsS --max-time 5 -o /dev/null {url}; "
                f"do [ $SECONDS -lt {limit} ] || exit 1; sleep 1; done"
            )
            code, output = await self.space.attempt(
                f"bash -c {shlex.quote(wait)}", timeout_s=limit + 30
            )
            if code != 0:
                logs = ""
                if env.compose:
                    _, logs = await self.space.attempt(
                        f"docker compose -f {shlex.quote(env.compose)} logs --no-color --tail 40"
                    )
                last = output.strip().splitlines()[-1:]
                return self._broken(
                    f"{env.ready.url} didn't answer within {limit} seconds",
                    "\n".join([*last, logs]),
                )
        await self.space.ignore_untracked()
        self.running = True
        return True

    def _broken(self, problem: str, output: str) -> bool:
        self.problem, self.output = problem, tail(output)
        return False

    async def test(self, command: str) -> TestProblem | None:
        """Run tests on what is checked out. Returns what is wrong, if anything."""
        started = time.monotonic()
        if self.on_command:
            self.on_command(command)
        code, output = await self.space.attempt(command, timeout_s=TEST_TIMEOUT_S)
        log.info("tests: %s: exit %s in %.0fs", command[:80], code, time.monotonic() - started)
        return TestProblem(tail(output), unfinished=code == TIMED_OUT) if code else None

    async def tests_broken_since(self, parent: str) -> TestProblem | None:
        """Run all tests on what is checked out. Returns what is wrong, unless they fail on
        `parent` too. The checkout is left clean, on the commit it was on."""
        assert self.env and self.env.test
        head = (await self.space.execute(f"cd {WORKDIR} && git rev-parse HEAD")).stdout.strip()
        problem, before = await self.test(self.env.test), None
        if problem and not problem.unfinished:  # what didn't finish can't be compared
            await self.space.reset(parent)
            before = await self.test(self.env.test)
        await self.space.reset(head)
        if problem is None:
            self.tests_note = "The tests pass."
        elif before is None or before.unfinished:
            return problem
        else:
            self.tests_note = "The tests fail, but they did before this too."
        return None

    def for_agent(self) -> str:
        """What an agent in this workspace should know about the app."""
        env = self.env
        if env is None:
            return ""
        text = "\nHow this repository's app is run is described in `.reviewer.yml`. "
        if self.running:
            text += f"It is running now{f', at {self.url}' if self.url else ''}, on the code "
            text += "as it was checked out. Use it where that settles a doubt. "
            if env.start:
                listed = "\n".join(f"  {c}" for c in env.start)
                text += f"After a change to the code, start it again with:\n\n{listed}\n"
        elif not self.problem:
            text += "It is set up here, but not running. "
            if env.start:
                text += "Start it with:\n\n" + "".join(f"  {c}\n" for c in env.start)
        else:
            text += f"It could not be started here: {self.problem}.\n"
            text += f"\n<output>\n{self.output}\n</output>\n" if self.output else ""
        if env.test:
            text += (
                f"\nThis runs all tests: `{env.test}`. That can take very long, so when you need "
                "tests, work out from it how to run only those that matter for what you do.\n"
            )
        return text + self.about_variables() + "\n"

    def about_variables(self) -> str:
        if not self.space.variables:
            return ""
        return (
            f"\nThe app's variables ({', '.join(self.space.variables)}) are in "
            f"`../{VARIABLES}`. Load them with `. ../{VARIABLES}` in the same command that "
            "needs them. Never print their values or put them in a file or in your answer.\n"
        )


@dataclass(frozen=True)
class _Ready:
    snapshot: SnapshotRef
    resources: Resources


class Environments:
    """Opens workspaces for pull requests, with the app set up if the repository has one."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        plugins: Plugins,
        saved: PluginSettings | None = None,
    ) -> None:
        self._sessions = sessions
        self._variables = Variables(saved)
        self._plugins = plugins
        self._queue = JobQueue(sessions)  # only to add to it

    async def row(self, repo: RepoRef) -> EnvironmentRow:
        key = (repo.forge, repo.full_name.lower())
        async with self._sessions() as session:
            row = await session.get(EnvironmentRow, key)
        return row or EnvironmentRow(forge=key[0], repo=key[1])

    async def _update(self, repo: RepoRef, **values: object) -> None:
        row = await self.row(repo)
        for name, value in values.items():
            setattr(row, name, value)
        async with self._sessions.begin() as session:
            await session.merge(row)

    async def set_draft(
        self, repo: RepoRef, state: str, text: str = "", url: str | None = None, file: str = ""
    ) -> None:
        draft = {"state": state, "text": text, "url": url, "file": file}
        await self._update(repo, draft=draft)

    async def update_draft(self, repo: RepoRef, state: str, draft: dict[str, Any]) -> bool:
        """Replace the draft, but only while it is in this state. Returns whether it was."""
        async with self._sessions.begin() as session:
            result = await session.execute(
                update(EnvironmentRow)
                .where(
                    EnvironmentRow.forge == repo.forge,
                    EnvironmentRow.repo == repo.full_name.lower(),
                    EnvironmentRow.draft["state"].as_string() == state,
                )
                .values(draft=draft)
            )
        return bool(result.rowcount)

    async def build_again(self, repo: RepoRef) -> None:
        """Have the next pull request replace the snapshot. It stays in use until then."""
        await self._update(repo, snapshot_key=None, failed_key=None, failed_at=None)

    def _ready(self, row: EnvironmentRow) -> _Ready | None:
        """The snapshot to start from, if it was made by the sandbox plugin that is in use."""
        if not row.snapshot or row.snapshot["provider"] != self._plugins.sandbox.name:
            return None
        return _Ready(SnapshotRef(**row.snapshot), Resources(**(row.resources or {})))

    async def refresh_later(self, ref: PullRequestRef) -> None:
        key = f"{JOB}:{ref.repo.forge}:{ref.repo.full_name}".lower()
        payload = {"pr": ref.model_dump(mode="json")}
        await self._queue.enqueue(JOB, payload, concurrency_key=key, dedupe_key=key, max_attempts=1)

    async def refresh(self, pr: PullRequest) -> None:
        """Make a new snapshot from the pull request's base branch, if it needs one."""
        async with _building[self._scope(pr)]:
            app = App(await self._boot(pr, None, Resources()))
            try:
                app.config = await self._read(app.space, app.space.base_tip)
                if app.env and app.env.setup:
                    key = await self._key(app.space, app.env, pr.ref.repo)
                    if not self._current(await self.row(pr.ref.repo), key, app.env):
                        await self._resize(app, pr, app.env.resources)
                        await self._build(app, pr, key)
            except InvalidConfig as exc:
                log.warning("%s of %s: %s", FILE, pr.ref.repo.full_name, exc)
            finally:
                await destroy(self._plugins, app.space.sandbox)

    async def _resize(self, app: App, pr: PullRequest, resources: Resources) -> None:
        """We only learn the size to use from the checkout. Start over if it isn't the default."""
        if resources != Resources():
            await destroy(self._plugins, app.space.sandbox)
            app.space = await self._boot(pr, None, resources)

    @staticmethod
    def _scope(pr: PullRequest) -> str:
        return f"{pr.ref.repo.forge}:{pr.ref.repo.full_name}".lower()

    @staticmethod
    def _current(row: EnvironmentRow, key: str, env: Environment) -> bool:
        young = row.built_at is not None and utcnow() - row.built_at < env.cache.max_age
        return row.snapshot_key == key and young

    @staticmethod
    def _failed_lately(row: EnvironmentRow, key: str) -> bool:
        return (
            row.failed_key == key
            and row.failed_at is not None
            and utcnow() - row.failed_at < RETRY_FAILED_BUILD
        )

    async def _boot(self, pr: PullRequest, ready: _Ready | None, resources: Resources) -> Workspace:
        variables = await self._variables.of(pr.ref.repo)
        sandbox = await boot(self._plugins, pr, resources, ready.snapshot if ready else None)
        try:
            base_tip, merge_base = await check_out(self._plugins, sandbox, pr)
            await install_agent(self._plugins, sandbox)
            if variables or ready:  # a snapshot has those of its time
                content = shell_file(variables).encode()
                await self._plugins.sandbox.write_file(sandbox, VARIABLES, content)
        except BaseException:
            await destroy(self._plugins, sandbox)
            raise
        return Workspace(self._plugins, sandbox, base_tip, merge_base, variables)

    async def _boot_latest(self, pr: PullRequest) -> tuple[Workspace, bool]:
        """A workspace, and whether it starts from a snapshot."""
        ready = self._ready(await self.row(pr.ref.repo))
        if ready:
            try:
                return await self._boot(pr, ready, ready.resources), True
            except (PluginError, CommandFailed) as exc:
                # Perhaps the provider dropped it. If so, it is made again.
                log.warning("could not start from %s: %s", ready.snapshot.name, exc)
                if self._ready(await self.row(pr.ref.repo)) == ready:
                    await self._update(pr.ref.repo, snapshot=None, snapshot_key=None)
        return await self._boot(pr, None, Resources()), False

    async def _read(self, space: Workspace, commit: str) -> RepoConfig:
        shown = await space.execute(
            f"cd {WORKDIR} && if git cat-file -e {commit}:{FILE} 2>/dev/null; "
            f"then git show {commit}:{FILE}; fi"
        )
        return parse(shown.stdout)

    async def _key(self, space: Workspace, env: Environment, repo: RepoRef) -> str:
        tree = await space.execute(f"cd {WORKDIR} && git ls-tree -r {space.base_tip}")
        return cache_key(env, tree.stdout, await self._variables.version(repo))

    @asynccontextmanager
    async def open(self, pr: PullRequest) -> AsyncIterator[App]:
        """A sandbox with the pull request checked out. Its app is set up, but not started."""
        space, prepared = await self._boot_latest(pr)
        app = App(space)
        try:
            try:
                app.config = await self._read(space, pr.head_sha)
            except InvalidConfig as exc:
                app.fail_setup(f"`{FILE}` isn't valid: {exc}", "")
            if app.env:
                await self._prepare(app, pr, prepared=prepared)
            yield app
        finally:
            await destroy(self._plugins, app.space.sandbox)

    @asynccontextmanager
    async def blank(self, pr: PullRequest, config: RepoConfig | None = None) -> AsyncIterator[App]:
        """A new sandbox with only the checkout, of the size that the config asks for."""
        config = config or RepoConfig()
        resources = config.environment.resources if config.environment else Resources()
        space = await self._boot(pr, None, resources)
        try:
            yield App(space, config)
        finally:
            await destroy(self._plugins, space.sandbox)

    async def _prepare(self, app: App, pr: PullRequest, *, prepared: bool) -> None:
        assert app.env
        try:
            base = await self._read(app.space, app.space.base_tip)
        except InvalidConfig:
            base = RepoConfig()  # the pull request may be what repairs it
        if (
            base.app
            and base.app.setup
            and Capability.SNAPSHOT in self._plugins.sandbox.capabilities
        ):
            await self._from_base(app, pr, base, prepared=prepared)
            return
        # The pull request adds the file, or there is nowhere to keep a snapshot.
        await self._resize(app, pr, app.env.resources)
        if await app.set_up():
            if app.config.routes:
                await install_browser(app.space)
            await app.space.ignore_untracked()

    async def _from_base(
        self, app: App, pr: PullRequest, base: RepoConfig, *, prepared: bool
    ) -> None:
        """Make sure that the workspace starts from a snapshot of the base branch's app."""
        repo = pr.ref.repo
        assert base.app
        key = await self._key(app.space, base.app, repo)
        if prepared:
            row = await self.row(repo)
            if not self._current(row, key, base.app) and not self._failed_lately(row, key):
                await self.refresh_later(pr.ref)  # an older one is good enough for now
            return
        async with _building[self._scope(pr)]:
            row = await self.row(repo)  # someone may have built it while we waited
            if self._failed_lately(row, key):
                app.fail_setup("its setup failed on the base branch", row.error or "")
                return
            if self._ready(row):
                await destroy(self._plugins, app.space.sandbox)
                app.space, prepared = await self._boot_latest(pr)
                if prepared:
                    return
            await self._resize(app, pr, base.app.resources)
            built = App(app.space, base)
            await self._build(built, pr, key)
        await app.space.check_out_head(pr.head_sha)
        if built.set_up_failed:
            app.fail_setup(built.problem, built.output)

    async def _build(self, app: App, pr: PullRequest, key: str) -> None:
        """Set the app up on the base branch, in its workspace, and keep a snapshot of that."""
        repo, started = pr.ref.repo, time.monotonic()
        assert app.env
        commit = app.space.base_tip
        log.info("setting up the app of %s at %s", repo.full_name, commit)
        await app.space.check_out(commit)
        if await app.set_up():
            if app.config.routes:
                await install_browser(app.space)
            if failed := await app.run(app.env.before_snapshot, SETUP_TIMEOUT_S):
                app.fail_setup(f"`{failed}` failed before the snapshot", app.output)
        if app.set_up_failed:
            log.warning("setup of %s failed: %s", repo.full_name, app.problem)
            error = f"{app.problem}\n\n{app.output}"
            await self._update(repo, failed_key=key, failed_at=utcnow(), error=error)
            return
        await app.space.ignore_untracked()
        old = self._ready(await self.row(repo))
        name = f"app-{repo.name}-{uuid4().hex[:12]}"
        snapshot = await self._plugins.sandbox.snapshot(app.space.sandbox, name)
        await self._update(
            repo,
            snapshot=snapshot.model_dump(),
            snapshot_key=key,
            commit=commit,
            resources=app.env.resources.model_dump(),
            built_at=utcnow(),
            build_seconds=round(time.monotonic() - started),
            failed_key=None,
            failed_at=None,
            error=None,
        )
        if old:
            try:
                await self._plugins.sandbox.delete_snapshot(old.snapshot)
            except PluginError as exc:
                log.warning("could not delete snapshot %s: %s", old.snapshot.name, exc)
