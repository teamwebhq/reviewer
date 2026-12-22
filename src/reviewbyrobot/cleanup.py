"""Deletes the pictures that nobody needs any more."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.db.models import ReportSectionRow, utcnow
from reviewbyrobot.domain import PullRequestRef, RepoRef
from reviewbyrobot.findings import Findings
from reviewbyrobot.plugins.interfaces import PluginError
from reviewbyrobot.plugins.loader import Plugins
from reviewbyrobot.reports import APP, EXPLORATION, PICTURES, artifact_key

log = logging.getLogger(__name__)

JOB = "pictures"
EVERY_S = 24 * 3600
# Pictures are stored a little before the report that shows them.
UNUSED_FOR = timedelta(days=1)
_NAME = re.compile(r"[0-9a-f]{32}")


def _shown(data: Any) -> set[str]:
    return set(_NAME.findall(json.dumps(data)))


def _without_pictures(data: Any) -> Any:
    if isinstance(data, dict):
        return {key: _without_pictures(value) for key, value in data.items()}
    if isinstance(data, list):
        return [_without_pictures(value) for value in data]
    return None if isinstance(data, str) and _NAME.fullmatch(data) else data


class Cleanup:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], plugins: Plugins, keep_days: int = 30
    ) -> None:
        self._sessions = sessions
        self._plugins = plugins
        self._findings = Findings(sessions)
        self._keep = timedelta(days=keep_days)

    async def sweep(self) -> int:
        """Delete what no report shows. Returns how many pictures that were."""
        stored = await self._plugins.store.keys(PICTURES)
        if not stored:
            return 0
        for ref in await self._with_pictures():
            if await self._closed_long_ago(ref):
                await self._remove_from_report(ref)
        shown = {artifact_key(name) for row in await self._sections() for name in _shown(row.data)}
        before = datetime.now(UTC) - UNUSED_FOR
        unused = [key for key, at in stored.items() if key not in shown and at < before]
        for key in unused:
            await self._plugins.store.delete(key)
        if unused:
            log.info("deleted %s of %s pictures", len(unused), len(stored))
        return len(unused)

    async def _sections(self) -> list[ReportSectionRow]:
        async with self._sessions() as session:
            query = select(ReportSectionRow).where(ReportSectionRow.name.in_((APP, EXPLORATION)))
            return list(await session.scalars(query))

    async def _with_pictures(self) -> set[PullRequestRef]:
        refs = set()
        for row in await self._sections():
            if row.forge == self._plugins.forge.name and _shown(row.data):
                owner, _, name = row.repo.rpartition("/")
                repo = RepoRef(forge=row.forge, owner=owner, name=name)
                refs.add(PullRequestRef(repo=repo, number=row.number))
        return refs

    async def _closed_long_ago(self, ref: PullRequestRef) -> bool:
        """Asks the forge, because an event may have been missed, or the repository switched off."""
        try:
            pr = await self._plugins.forge.get_pull_request(ref)
        except PluginError as exc:
            log.info("keeping the pictures of %s: %s", ref, exc)
            return False
        closed_at = (await self._findings.state(ref)).closed_at
        if pr.is_open:
            if closed_at:
                await self._findings.update_state(ref, closed_at=None)
            return False
        if closed_at is None:
            closed_at = utcnow()
            await self._findings.update_state(ref, closed_at=closed_at)
        return utcnow() - closed_at >= self._keep

    async def _remove_from_report(self, ref: PullRequestRef) -> None:
        async with self._sessions.begin() as session:
            for name in (APP, EXPLORATION):
                key = (ref.repo.forge, ref.repo.full_name, ref.number, name)
                row = await session.get(ReportSectionRow, key)
                if row and _shown(row.data):
                    row.data = {**_without_pictures(row.data), "pictures_removed": True}
