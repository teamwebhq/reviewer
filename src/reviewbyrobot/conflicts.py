"""Resolving merge conflicts, by merging the base branch into the pull request's branch."""

from __future__ import annotations

import logging
import shlex

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.domain import AgentTaskKind, Merge, Mergeability, PullRequest, PullRequestRef
from reviewbyrobot.environment import App, Environments, TestProblem
from reviewbyrobot.findings import Findings
from reviewbyrobot.fixes import ATTEMPTS, TRIES, AgentFailed, cannot_push, code, run_task
from reviewbyrobot.plugin_settings import PluginSettings
from reviewbyrobot.plugins.interfaces import HeadMoved, PluginError, UnsupportedOperation
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.reports import Reports
from reviewbyrobot.review_settings import Policy, ReviewSettingsStore
from reviewbyrobot.workspace import IDENTITY, WORKDIR, CommandFailed

log = logging.getLogger(__name__)
COMMENT = "conflicts"  # there is one comment about this, which is kept up to date


class Resolution(BaseModel):
    resolved: bool = Field(
        description="True only if every conflict is resolved and you are confident that the "
        "result keeps what both sides meant"
    )
    explanation: str = Field(
        description="At most 80 words, for the pull request: how you resolved the conflicts, or "
        "what you need to know to do it. People read it after your work was committed and "
        "pushed, so don't describe the state of the merge or the working directory"
    )
    test_command: str = Field(
        default="",
        description="If you were told to give one: the command that runs the tests for this merge",
    )


TESTED = """
As `test_command`, give the command that tests this merge. Follow what the repository says about
which tests to run. If it says nothing, run all of them if that takes a few minutes at most, and
otherwise those that matter: the tests of the files that conflicted, and of code that one side
changed and the other uses. It runs in a new shell in the root of the checkout after you finish, and
has to test the code as you leave it. The merge is only pushed if it succeeds. People are told what
ran and how it went, so leave that out of your explanation. If a test fails on either side without
the merge too, leave it out of the command, and name it in your explanation. If no test covers what
you resolved, give no command, and say how you checked it.
"""

BROKE_TESTS = """
You did this already: the conflicts are resolved and staged, and the merge is still in progress.
But when I ran your `test_command`, {problem}:

    {command}

Find out why, and repair the merge. Only change a test if what it expects is wrong now. If the
merge isn't to blame, repair the command, or have it run fewer tests if it took too long. If you
can't solve it, say that it isn't resolved.

<output>
{output}
</output>

Give the explanation for the merge as a whole.
"""


def resolve_prompt(pr: PullRequest, base: str, files: list[str], hint: str) -> str:
    listed = "\n".join(f"- {f}" for f in files)
    text = f"""
Its branch conflicts with `{pr.base_branch}`. A `git merge` of `{pr.base_branch}` ({base}) into it
is in progress, and stopped at conflicts in these files:

{listed}

Resolve them. First find out what each side changed and why: `git log --merge -p` and
`git log HEAD..MERGE_HEAD -- <file>` help. Keep what both sides meant, not just what makes the
markers go away. Look for places that merged without a conflict but no longer fit together, such as
a renamed function that the other side still calls. Run the relevant tests or a quick check if you
can.

Change nothing else, and remove any files that don't belong in the commit. Leave the merge in
progress: don't commit, abort or push. If the two sides contradict each other and choosing is up to
the author, don't guess: say that it isn't resolved, and what has to be decided.
"""
    if hint:
        text += f"\nThe person who asked you to do this adds:\n\n<hint>\n{hint}\n</hint>\n"
    return text


class Resolver:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        plugins: Plugins,
        saved: PluginSettings | None = None,
    ) -> None:
        self._plugins = plugins
        self._environments = Environments(sessions, plugins, saved)
        self._findings = Findings(sessions)
        self._reports = Reports(sessions)
        self._settings = ReviewSettingsStore(sessions)

    async def resolve(self, ref: PullRequestRef, *, asked: bool = False, hint: str = "") -> None:
        """Merge the base branch if it conflicts. Unless someone asked, only where the settings
        say so, and once per head: a push to the base branch shouldn't repeat what failed."""
        forge = self._plugins.forge
        policy = await self._settings.policy(ref.repo)
        if not asked and not policy.resolve_conflicts:
            return
        for _ in range(ATTEMPTS):
            pr = await forge.get_pull_request(ref)
            if problem := cannot_push(pr):
                if asked:
                    await forge.comment(ref, f"I can't push to this pull request: {problem}.")
                return
            state = await self._findings.state(ref)
            if not asked and (pr.is_draft or state.conflict_tried_head == pr.head_sha):
                return
            match await forge.mergeability(ref):
                case Mergeability.UNKNOWN:
                    raise PluginError("the forge doesn't know yet whether there are conflicts")
                case Mergeability.MERGEABLE:
                    if asked:
                        await forge.comment(ref, f"There are no conflicts with `{pr.base_branch}`.")
                    return
            await self._findings.update_state(ref, conflict_tried_head=pr.head_sha)
            try:
                await self._merge(pr, policy, hint)
                return
            except HeadMoved:
                log.info("%s#%s moved during a merge", ref.repo.full_name, ref.number)
            except Exception:
                log.exception("could not merge into %s#%s", ref.repo.full_name, ref.number)
                await self._say(pr, "Something went wrong on my side; the log has the details.")
                return

    async def _say(self, pr: PullRequest, problem: str) -> None:
        what = f"Couldn't resolve the conflicts with {pr.base_branch}"
        await self._reports.log(pr.ref, what)
        await self._plugins.forge.comment(
            pr.ref,
            f"This branch conflicts with `{pr.base_branch}`, and I couldn't resolve that. "
            f"{problem}\n\n<sub>Resolve it yourself, or tell me how with "
            "`/reviewer resolve <what to do>`.</sub>",
            sticky_key=COMMENT,
        )

    async def _try(
        self, app: App, pr: PullRequest, policy: Policy, base: str, files: list[str], prompt: str
    ) -> tuple[Resolution, str]:
        """Have the agent resolve the conflicts. Returns its answer, and the merge as a diff to
        the base branch if it did."""
        space = app.space
        schema = Resolution.model_json_schema()
        output = await run_task(app, pr, policy, AgentTaskKind.RESOLVE_CONFLICTS, prompt, schema)
        try:
            result = Resolution.model_validate(output)
        except ValidationError as exc:
            raise AgentFailed(f"the agent's answer doesn't fit the schema: {exc}") from exc
        if not result.resolved:
            return result, ""
        quoted = " ".join(shlex.quote(f) for f in files)
        # Had the agent aborted the merge, this commit would undo the base branch's changes.
        await space.execute(
            f'cd {WORKDIR} && test "$(git rev-parse HEAD MERGE_HEAD | xargs)" = '
            f"'{pr.head_sha} {base}' && "
            f"! grep -sqE '^(<{{7}}|>{{7}})( |$)' -- {quoted} && git add -A && "
            f"git diff --cached --binary --full-index --no-ext-diff {base} >../merge.diff"
        )
        diff = (await space.read_file("merge.diff")).decode(errors="surrogateescape")
        if name := await space.leaks(diff, pr.head_sha):
            raise AgentFailed(f"the merge contains the value of {name}")
        return result, diff

    async def _merge(self, pr: PullRequest, policy: Policy, hint: str) -> None:
        async with self._environments.open(pr) as app:
            await app.start()
            space = app.space
            base = space.base_tip
            merge = await space.execute(
                f"cd {WORKDIR} && git config merge.conflictStyle zdiff3 && "
                f"{{ git {IDENTITY} merge -q --no-commit --no-ff {base} >/dev/null || true; }} && "
                "git rev-parse -q --verify MERGE_HEAD >/dev/null && "
                "git diff --name-only -z --diff-filter=U"
            )
            files = [f for f in merge.stdout.split("\0") if f]
            if not files:
                log.info("%s#%s merges cleanly after all", pr.ref.repo.full_name, pr.ref.number)
                return
            tests = bool(app.env and app.env.test)
            prompt = resolve_prompt(pr, base, files, hint) + (TESTED if tests else "")
            again, note = "", ""
            broken: tuple[Resolution, TestProblem] | None = None
            for _ in range(TRIES):
                try:
                    result, diff = await self._try(app, pr, policy, base, files, prompt + again)
                except AgentFailed, CommandFailed, PluginError:
                    if broken is None:
                        raise
                    log.warning("the second try at a merge failed", exc_info=True)
                    break
                if not result.resolved:
                    if broken is None:
                        await self._say(pr, result.explanation)
                        return
                    break
                broken = None
                if not tests:
                    break
                if not result.test_command.strip():
                    note = "I found no tests that cover this, so I ran none."
                    break
                problem = await app.test(result.test_command)
                if problem is None:
                    note = f"The tests for this pass: {code(result.test_command)}"
                    break
                broken = result, problem
                again = BROKE_TESTS.format(
                    problem=problem, command=result.test_command, output=problem.output
                )
                # The merge is in the index. Drop what the tests left behind.
                await space.execute(f"cd {WORKDIR} && git checkout -q -- . && git clean -fdq")
            if broken:
                result, problem = broken
                fence = "`" * 4
                await self._say(
                    pr,
                    f"I merged it, but then {problem}, so I didn't push it. "
                    f"What I ran: {code(result.test_command)}\n\n"
                    f"<details><summary>Output of the tests</summary>\n\n{fence}\n"
                    f"{problem.output}\n{fence}\n</details>",
                )
                return

        listed = ", ".join(f"`{f}`" for f in files)
        what = f"the conflicts with {pr.base_branch}"
        message = f"Merge branch '{pr.base_branch}' into {pr.head_branch}\n\nConflicts:\n"
        message += "".join(f"\t{f}\n" for f in files)
        try:
            commit = await self._plugins.forge.push_merge(
                pr, Merge(message=message, base_sha=base, diff=diff)
            )
        except UnsupportedOperation as exc:
            await self._say(pr, f"I couldn't push the merge: {exc}.")
            return
        await self._findings.pushed(self._plugins.forge, pr, commit.sha)
        await self._reports.log(pr.ref, f"Resolved {what} in {commit.sha[:7]}")
        await self._plugins.forge.comment(
            pr.ref,
            f"I merged `{pr.base_branch}` in {commit.sha} and resolved the conflicts in {listed}. "
            f"{result.explanation} {note}".strip(),
            sticky_key=COMMENT,
        )
