"""Resolving merge conflicts, by merging the base branch into the pull request's branch."""

from __future__ import annotations

import logging
import shlex

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.domain import AgentTaskKind, Merge, Mergeability, PullRequest, PullRequestRef
from reviewbyrobot.environment import Environments
from reviewbyrobot.findings import Findings
from reviewbyrobot.fixes import ATTEMPTS, AgentFailed, cannot_push, run_task
from reviewbyrobot.plugin_settings import PluginSettings
from reviewbyrobot.plugins.interfaces import HeadMoved, PluginError, UnsupportedOperation
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.reports import Reports
from reviewbyrobot.review_settings import Policy, ReviewSettingsStore
from reviewbyrobot.workspace import IDENTITY, WORKDIR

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
            output = await run_task(
                app,
                pr,
                policy,
                AgentTaskKind.RESOLVE_CONFLICTS,
                resolve_prompt(pr, base, files, hint),
                Resolution.model_json_schema(),
            )
            try:
                result = Resolution.model_validate(output)
            except ValidationError as exc:
                raise AgentFailed(f"the agent's answer doesn't fit the schema: {exc}") from exc
            if not result.resolved:
                await self._say(pr, result.explanation)
                return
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
            if app.env and app.env.test:
                output_of_tests = await app.tests_broken_since(pr.head_sha)
                if output_of_tests is not None:
                    fence = "`" * 4
                    await self._say(
                        pr,
                        "I merged it, but then the tests fail, so I didn't push it.\n\n"
                        f"<details><summary>Output of the tests</summary>\n\n{fence}\n"
                        f"{output_of_tests}\n{fence}\n</details>",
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
            f"{result.explanation} {app.tests_note}".strip(),
            sticky_key=COMMENT,
        )
