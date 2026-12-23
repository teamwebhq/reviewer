"""Stopping work on a commit that is no longer the head of its pull request."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine

from reviewbyrobot.domain import PullRequest
from reviewbyrobot.plugins.interfaces import Forge, PluginError

log = logging.getLogger(__name__)
CHECK_S = 30.0  # how often to ask the forge


class Outdated(Exception):
    """Somebody pushed. The message is the new head."""


async def _check(forge: Forge, pr: PullRequest) -> None:
    try:
        head = (await forge.get_pull_request(pr.ref)).head_sha
    except PluginError as exc:  # the work matters more
        log.info("could not see whether %s has moved: %s", pr.ref, exc)
        return
    if head != pr.head_sha:
        raise Outdated(head)


async def unless_outdated[T](forge: Forge, pr: PullRequest, work: Coroutine[None, None, T]) -> T:
    """The result of `work`, which is stopped as soon as the pull request has another head. That
    raises `Outdated`, also if it is only found out once the work is done."""
    task = asyncio.create_task(work)
    try:
        while not (await asyncio.wait({task}, timeout=CHECK_S))[0]:
            await _check(forge, pr)
        result = task.result()
        await _check(forge, pr)
        return result
    finally:  # also when the reviewer itself shuts down
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
