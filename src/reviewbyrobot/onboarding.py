"""Writes a repository's first `.reviewer.yml`, tries it out, and proposes it."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.db.models import Job, utcnow
from reviewbyrobot.domain import (
    AgentTask,
    AgentTaskKind,
    BranchTip,
    Patch,
    PullRequest,
    PullRequestRef,
    RepoRef,
)
from reviewbyrobot.environment import (
    SETUP_TIMEOUT_S,
    START_TIMEOUT_S,
    TEST_TIMEOUT_S,
    App,
    Environments,
)
from reviewbyrobot.jobs import JobQueue
from reviewbyrobot.plugin_settings import PluginSettings
from reviewbyrobot.plugins.interfaces import PluginError, Watchable
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.repo_config import FILE, InvalidConfig, parse
from reviewbyrobot.screenshots import take
from reviewbyrobot.variables import redact
from reviewbyrobot.workspace import IDENTITY, WORKDIR, Workspace

log = logging.getLogger(__name__)
JOB = "init"
WORKING, PROPOSED, FAILED = "working", "proposed", "failed"
STOPPING, STOPPED = "stopping", "stopped"
WATCH_S = 10.0  # how often to look at what it is doing, and whether it has to stop
LOOK_TIMEOUT_S = 60
MAX_STEPS = 15
TRIES = 3
AGENT_TIMEOUT_S = 5400  # it has to build the app, too

PROMPT = f"""\
This repository is checked out in the current directory. A tool that reviews its pull requests can
run its app, if the file `{FILE}` in its root says how. Write that file. It doesn't exist yet.

Here is one with everything in it. Every part is optional, and unknown keys are errors:

```yaml
environment:
  compose: docker-compose.yml     # only used to show logs when the app doesn't start
  env_file: .env                  # the app's variables are written here, if it reads such a file
  setup:                          # slow, and the same for every pull request
    - docker compose build
    - docker compose up -d --wait db
    - docker compose run --rm web ./seed
  cache:                          # setup runs again when one of these files changes
    key_files: [docker-compose.yml, Dockerfile, "**/*.lock"]
    max_age: 7d
  before_snapshot: docker compose stop
  start:                          # for each pull request, on its own code
    - docker compose build
    - docker compose up -d
  ready: {{ url: "http://localhost:8000/healthz", timeout: 120 }}
  test: docker compose run --rm --build web pytest -q
  resources: {{ cpu: 4, memory_gb: 8 }}

preview:
  port: 8000
  about: |                        # only if several apps run: what each is, and how to reach it
    The admin is at http://localhost:8000. The shop is at http://localhost:8001 and calls its API.
  screenshots:
    login: {{ url: /login, fill: {{ "[name=user]": "demo" }}, submit: "button" }}
    routes: ["/", "/settings"]

projections:
  sql-schema: {{ engine: mysql, command: docker compose exec -T db mariadb -N -B -uapp -papp app }}
  flask-routes: {{ command: docker compose run --rm -T web flask routes }}
```

How it is used:

- Commands run in the root of a fresh checkout, on a Linux machine with Docker, git and Node, as
  you have it here. Each starts in a new shell, and must end by itself: start servers in the
  background, in a way that survives the command.
- `setup` runs once on the main branch, followed by `before_snapshot`. The disk is kept, but no
  processes. Then, for every pull request, its code is checked out over that and `start` runs. So
  put databases, their test data and dependencies in `setup`, and stop databases cleanly in
  `before_snapshot`. `start` must get the pull request's code running, and apply its migrations.
- `ready.url` has to answer with a success, without signing in.
- `test` must test the code that is checked out. If an image contains the code, it has to be built
  again. Leave tests out that need the internet or real accounts. It runs all of them. To
  check a fix or a merge, an agent runs this if it is quick, and otherwise works out from it how to
  run only those that matter.
- If the repository has several apps that work together, start all of them. `port` is the one that
  people use most, and `about` tells the agents about all of them: what each is for, its full
  address, how to sign in, and how they depend on each other. `ready.url` is best a page that needs
  them all. `routes` can have full addresses, for pages of the other apps.
- If several Compose services share an image, let only one of them build it.
- `routes` are up to 8 pages that show most of the app, the same on every visit. `fill` maps CSS
  selectors to what to type. Only use an account that the repository itself creates for
  development or tests. If the app has no such data, leave the login out.
- `projections` show what a pull request changes in the structure of the app, and run while it is
  up. `sql-schema` is for MySQL, MariaDB (engine `mysql`) and PostgreSQL (engine `postgres`): its
  command reads SQL from stdin and prints rows with tabs between the columns and nothing else, for
  PostgreSQL `psql -At -F "$(printf '\\t')"`. `flask-routes` is only for Flask. Add those that fit.
- The commands get the app's variables as environment variables. Never write a secret into the
  file. In `fill`, `"$NAME"` stands for the value of a variable.

Use what the repository already has: its Compose files, scripts, CI workflows and documentation.
Prefer the way its developers start it. Leave out what it doesn't need. Explain in short comments
what isn't obvious.

Work it out by doing it: run every command that you put in the file, in that order, and check that
the app answers. Change no other file of the repository. If it can't work without such a change,
say which one.

Finish as soon as that works. The file is then tried on a fresh machine, with all its commands,
tests and screenshots, and you get to repair what goes wrong. So don't do that work twice:

- Don't start over to prove that the file works from nothing, and don't repeat what has passed.
- Check that the tests start and can reach what they need, with a few of them. Don't run them all.
- Take no screenshots of the routes. It is enough that they answer and that the login works once.
- Don't wait for longer than you have to. Let a command end by itself instead of watching its log
  for a certain line. If you must wait for something, look every few seconds, stop as soon as it
  is there or what you wait for has died, and give up after a minute or two without progress.

You have {AGENT_TIMEOUT_S // 60} minutes. Write the file as soon as you have something that
could work, and keep it up to date with what you find out: when the time is up, it is tried as it
stands. Each command also has a limit when it is tried: {SETUP_TIMEOUT_S // 60} minutes in `setup`,
{START_TIMEOUT_S // 60} in `start`, and {TEST_TIMEOUT_S // 60} for all of `test`.
"""

AGAIN = """

You wrote the file already; it is there. I ran it on a fresh machine, and this went wrong:

{problem}

<output>
{output}
</output>

Find out why and repair the file. If the file isn't to blame, for example because the tests fail
in the repository itself, leave it as it is and explain that.
"""


UNFINISHED = (
    "The agent didn't get to finish this, so nobody has described the file. "
    "This is how far it got. Read it with care."
)


class Needed(BaseModel):
    name: str = Field(description="Name of the environment variable")
    why: str = Field(description="What it is for, in a few words")


class Draft(BaseModel):
    written: bool = Field(
        description="Whether you wrote the file. False if there is no app to run and no test"
    )
    explanation: str = Field(
        description="Two to four plain sentences for the repository's developers: how the file "
        "starts and tests the app, what you left out and why, or why it can't be done"
    )
    variables: list[Needed] = Field(
        default=[],
        description="Variables that the app needs and that somebody has to give a value, because "
        "the repository has no usable default. Leave out those that are only nice to have",
    )


@dataclass
class Trial:
    """What happened when we ran the file ourselves."""

    works: list[str] = field(default_factory=list)
    problem: str = ""
    output: str = ""
    starts: bool = False


class CannotDraft(Exception):
    """With a reason for people."""


class Stopped(Exception):
    """Somebody pressed the button."""


@dataclass
class Progress:
    """What the page shows while this is going on."""

    phase: str = "Starting a machine"
    steps: list[str] = field(default_factory=list)  # the latest
    tried: list[str] = field(default_factory=list)  # what went wrong in each try so far
    file: str = ""  # as last tried
    agent_in: Workspace | None = None  # where to look for what the agent is doing

    def begin(self, phase: str, agent_in: Workspace | None = None) -> None:
        self.phase, self.steps, self.agent_in = phase, [], agent_in

    def command(self, command: str) -> None:
        self.steps = [*self.steps, f"$ {command}"][-MAX_STEPS:]

    async def look(self) -> None:
        space = self.agent_in
        if space is None or not isinstance(space.plugins.agent, Watchable):
            return
        try:
            async with asyncio.timeout(LOOK_TIMEOUT_S):
                steps = await space.plugins.agent.activity(space.plugins.sandbox, space.sandbox)
        except (PluginError, TimeoutError) as exc:
            log.info("could not see what the agent is doing: %s", exc)
            return
        if steps and space is self.agent_in:
            self.steps = redact(steps, space.variables)[-MAX_STEPS:]


def _seconds(since: float) -> str:
    return f"{round(time.monotonic() - since)} seconds"


class Onboarding:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        plugins: Plugins,
        public_url: str | None = None,
        saved: PluginSettings | None = None,
    ) -> None:
        self._plugins = plugins
        self._environments = Environments(sessions, plugins, saved)
        self._sessions = sessions
        self._queue = JobQueue(sessions)  # only to add to it
        self._public_url = (public_url or "").rstrip("/")

    @staticmethod
    def _key(repo: RepoRef) -> str:
        return f"{JOB}:{repo.forge}:{repo.full_name}".lower()

    async def stop(self, repo: RepoRef) -> None:
        """Have it stop. The job notices by itself, which takes a few seconds."""
        draft = (await self._environments.row(repo)).draft or {}
        if draft.get("state") not in (WORKING, STOPPING):
            return
        async with self._sessions() as session:
            job = select(Job.id).where(
                Job.kind == JOB,
                Job.concurrency_key == self._key(repo),
                Job.status.in_(["queued", "running"]),
            )
            going = await session.scalar(job.limit(1)) is not None
        state = STOPPING if going else STOPPED
        await self._environments.update_draft(repo, draft["state"], {**draft, "state": state})

    async def begin(self, repo: RepoRef, asked_on: PullRequestRef | None = None) -> None:
        key = self._key(repo)
        payload = {
            "repo": repo.model_dump(mode="json"),
            "asked_on": asked_on.model_dump(mode="json") if asked_on else None,
        }
        await self._environments.set_draft(repo, WORKING)
        await self._queue.enqueue(JOB, payload, concurrency_key=key, dedupe_key=key, max_attempts=1)

    async def run(self, repo: RepoRef, asked_on: PullRequestRef | None) -> None:
        url, progress = None, Progress()
        try:
            url, text = await self._watched(repo, progress)
            state = PROPOSED
        except Stopped:
            state, text = STOPPED, "Somebody stopped me."
        except CannotDraft as exc:
            state, text = FAILED, str(exc)
        except Exception:
            log.exception("could not write a %s for %s", FILE, repo.full_name)
            state = FAILED
            text = "Something went wrong on my side. The reviewer's log has the details."
        # Without a pull request, this is the only place where the work is kept.
        await self._environments.set_draft(repo, state, text, url, "" if url else progress.file)
        if asked_on:
            said = f"I proposed a `{FILE}`: {url}" if url else f"No `{FILE}` yet. {text}"
            await self._plugins.forge.comment(asked_on, said)

    async def _watched(self, repo: RepoRef, progress: Progress) -> tuple[str, str]:
        """Do it, and meanwhile keep the page up to date and see whether to stop."""
        started = utcnow().isoformat()

        async def show() -> None:
            draft = {
                "state": WORKING,
                "started": started,
                "seen": utcnow().isoformat(),
                "phase": progress.phase,
                "steps": progress.steps,
                "tried": progress.tried,
            }
            if not await self._environments.update_draft(repo, WORKING, draft):
                raise Stopped

        await show()
        work = asyncio.create_task(self._propose(repo, progress))
        try:
            while not (await asyncio.wait({work}, timeout=WATCH_S))[0]:
                await progress.look()
                await show()
            return work.result()
        finally:  # also when the reviewer itself shuts down
            if not work.done():
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)

    async def _propose(self, repo: RepoRef, progress: Progress) -> tuple[str, str]:
        """Returns the address of the pull request, and what to say about it."""
        tip = await self._plugins.forge.default_branch(repo)
        # Workspaces are made for pull requests. This one would change nothing.
        pr = PullRequest(
            ref=PullRequestRef(repo=repo, number=0),
            title=f"Add {FILE}",
            author="reviewer",
            head_sha=tip.sha,
            head_branch=tip.name,
            base_sha=tip.sha,
            base_branch=tip.name,
        )
        async with self._environments.blank(pr) as app:
            code, _ = await app.space.attempt(f"test ! -e {FILE}")
            if code != 0:
                raise CannotDraft(f"`{tip.name}` has a `{FILE}` already.")
            draft, trial = await self._write(app, pr, progress)
            progress.begin("Opening a pull request")
            patch = await self._patch(app, tip)
        ref = await self._plugins.forge.propose(
            tip,
            branch=f"reviewer/run-the-app-{uuid4().hex[:6]}",
            patch=patch,
            title=f"Add {FILE}, so that pull requests can be tried out",
            body=self._body(repo, draft, trial),
        )
        url = (await self._plugins.forge.get_pull_request(ref)).url or f"#{ref.number}"
        return url, draft.explanation

    async def _write(self, app: App, pr: PullRequest, progress: Progress) -> tuple[Draft, Trial]:
        """Have the agent write the file, and run it ourselves on a machine that the agent hasn't
        touched, until it works or the agent has nothing left to change."""
        again, before, tries, trial = "", "", 0, Trial()
        draft = Draft(written=False, explanation="")
        while True:
            what = "repairing" if tries else "writing"
            progress.begin(f"Try {tries + 1} of {TRIES}: the agent is {what} the file", app.space)
            try:
                draft = await self._ask(app, PROMPT + app.about_variables() + again)
            except PluginError as exc:
                log.warning("%s: the agent didn't finish: %s", pr.ref.repo.full_name, exc)
                text = await self._file(app)
                if text in (None, before):  # it added nothing to what we tried already
                    if trial.starts:
                        break
                    raise CannotDraft(self._gave_up(exc, trial)) from exc
                draft = Draft(written=True, explanation=UNFINISHED)
            else:
                if not draft.written:
                    raise CannotDraft(draft.explanation)
                text = await self._file(app)
            if text is None:
                raise CannotDraft("The agent said that it wrote the file, but didn't.")
            progress.file = str(redact(text, app.space.variables))
            if text != before:
                tries += 1
                progress.begin(f"Try {tries} of {TRIES}: running the file on a fresh machine")
                trial = await self._try(pr, text, progress)
                if trial.problem:
                    progress.tried.append(trial.problem)
                log.info("%s: try %d: %s", pr.ref.repo.full_name, tries, trial.problem or "works")
            if not trial.problem or text == before or tries == TRIES:
                break
            before = text
            again = AGAIN.format(problem=trial.problem, output=trial.output or "(none)")
        if not trial.starts:
            raise CannotDraft(self._why_not(pr.ref.repo, draft, trial))
        return draft, trial

    @staticmethod
    async def _file(app: App) -> str | None:
        try:
            return (await app.space.read_file(f"{WORKDIR}/{FILE}")).decode()
        except PluginError, UnicodeDecodeError:
            return None

    @staticmethod
    def _gave_up(exc: PluginError, trial: Trial) -> str:
        why = f"The agent didn't finish: {exc}."
        return f"{why}\n\nBefore that: {trial.problem}" if trial.problem else why

    async def _ask(self, app: App, prompt: str) -> Draft:
        result = await app.space.run_agent(
            AgentTask(
                kind=AgentTaskKind.CONFIGURE,
                workdir=WORKDIR,
                prompt=prompt,
                output_schema=Draft.model_json_schema(),
                allow_edits=True,
                timeout_s=AGENT_TIMEOUT_S,
            )
        )
        if not result.ok or result.output is None:
            raise PluginError(result.error or "the agent failed")
        try:
            return Draft.model_validate(result.output)
        except ValidationError as exc:
            raise PluginError(f"the agent's answer doesn't fit the schema: {exc}") from exc

    async def _try(self, pr: PullRequest, text: str, progress: Progress) -> Trial:
        trial = Trial()
        try:
            config = parse(text)
        except InvalidConfig as exc:
            trial.problem = f"The file isn't valid: {exc}"
            return trial
        env = config.app
        if env is None:
            trial.problem = "The file has no setup, start or test commands."
            return trial
        async with self._environments.blank(pr, config) as app:
            app.on_command = progress.command
            await app.space.write_file(f"{WORKDIR}/{FILE}", text.encode())
            began = time.monotonic()
            ready = await app.set_up()
            if ready and (failed := await app.run(env.before_snapshot, SETUP_TIMEOUT_S)):
                app.fail_setup(f"`{failed}` failed after the setup", app.output)
                ready = False
            if ready and env.setup:
                trial.works.append(f"Setup works, and took {_seconds(began)}.")
            began = time.monotonic()
            if not ready or not await app.start():
                trial.problem, trial.output = f"{app.problem}.", app.output
                return trial
            trial.starts = True
            if env.ready:
                trial.works.append(f"The app starts and answers, after {_seconds(began)}.")
            elif env.start:
                trial.works.append("The start commands succeed.")
            await self._try_pages(app, trial)
            if env.test:
                if problem := await app.test(env.test):
                    said = str(problem)
                    trial.problem = f"{said[0].upper()}{said[1:]}. {trial.problem}".strip()
                    trial.output = problem.output
                else:
                    trial.works.append("The tests pass.")
        return trial

    async def _try_pages(self, app: App, trial: Trial) -> None:
        if not app.config.routes:
            return
        shots = await take(app.space, app.config, "trial")
        good = [r for r in app.config.routes if r in shots and shots[r].status < 400]
        if good:
            trial.works.append(f"Pictures can be taken of {', '.join(f'`{r}`' for r in good)}.")
        if bad := [r for r in app.config.routes if r not in good]:
            said = [f"{r} answers {shots[r].status}" if r in shots else r for r in bad]
            trial.problem = f"No picture could be taken of: {', '.join(said)}."

    async def _patch(self, app: App, tip: BranchTip) -> Patch:
        """Only the file, whatever else the agent left behind."""
        message = f"Add {FILE}\n\nIt says how to start and test the app for reviews."
        await app.space.write_file("message", message.encode())
        await app.space.execute(
            f"cd {WORKDIR} && cp {FILE} ../draft && git reset -q --hard {tip.sha} && "
            f"cp ../draft {FILE} && git add -f {FILE} && "
            f"git {IDENTITY} commit -q --no-verify --no-gpg-sign -F ../message && "
            "git format-patch -1 --binary --stdout >../patch"
        )
        mbox = (await app.space.read_file("patch")).decode(errors="surrogateescape")
        if name := await app.space.leaks(mbox, tip.sha):
            raise CannotDraft(f"The file would contain the value of the variable `{name}`.")
        return Patch(message=message, mbox=mbox)

    def _needed(self, repo: RepoRef, draft: Draft) -> str:
        if not draft.variables:
            return ""
        needed = ", ".join(f"`{v.name}` ({v.why})" for v in draft.variables)
        where = "under Variables on the repository's page in the reviewer"
        if self._public_url:
            where += f", {self._public_url}/repos/{repo.full_name}#variables"
        return f"It needs {needed}. Use test accounts only, and set the values {where}"

    def _why_not(self, repo: RepoRef, draft: Draft, trial: Trial) -> str:
        parts = [f"The app doesn't start with what I tried. {trial.problem}", draft.explanation]
        return "\n\n".join(p for p in [*parts, self._needed(repo, draft)] if p)

    def _body(self, repo: RepoRef, draft: Draft, trial: Trial) -> str:
        works = "\n".join(f"- {line}" for line in trial.works)
        parts = [
            draft.explanation,
            f"I ran this file on a fresh machine:\n\n{works}" if works else "",
            f"What doesn't work yet: {trial.problem}" if trial.problem else "",
            self._needed(repo, draft),
            "Once this is merged, I start the app for every pull request, test my fixes before I "
            "push them, and show what changes on the pages.",
        ]
        return "\n\n".join(p for p in parts if p)
