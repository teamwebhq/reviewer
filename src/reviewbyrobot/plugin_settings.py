"""Values that people enter in the web view, encrypted at rest: options of plugins, and variables
of the apps under review."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Mapping
from datetime import datetime

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.config import DEV_ENCRYPTION_KEY
from reviewbyrobot.db.models import PluginSetting, utcnow


class SettingsError(Exception):
    pass


class PluginSettings:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], encryption_key: str) -> None:
        self._sessions = sessions
        self._writable = encryption_key != DEV_ENCRYPTION_KEY
        digest = hashlib.sha256(encryption_key.encode()).digest()
        self._fernet = Fernet(base64.urlsafe_b64encode(digest))

    def check_writable(self) -> None:
        if not self._writable:
            raise SettingsError("Set ENCRYPTION_KEY to a long random value before saving secrets.")

    async def get(self, kind: str, plugin: str) -> dict[str, str]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(PluginSetting).where(
                    PluginSetting.kind == kind, PluginSetting.plugin == plugin
                )
            )
            try:
                return {r.name: self._fernet.decrypt(r.value_encrypted).decode() for r in rows}
            except InvalidToken:
                raise SettingsError(
                    f"can't decrypt the saved {kind} settings: ENCRYPTION_KEY has changed"
                ) from None

    async def saved(self, kind: str, plugin: str) -> dict[str, datetime]:
        """The names, and when each was saved."""
        async with self._sessions() as session:
            query = select(PluginSetting.name, PluginSetting.updated_at).where(
                PluginSetting.kind == kind, PluginSetting.plugin == plugin
            )
            rows = await session.execute(query.order_by(PluginSetting.name))
            return {name: at for name, at in rows}

    async def remove(self, kind: str, plugin: str, name: str) -> None:
        async with self._sessions.begin() as session:
            if row := await session.get(PluginSetting, (kind, plugin, name)):
                await session.delete(row)

    async def save(self, kind: str, plugin: str, options: Mapping[str, str]) -> None:
        self.check_writable()
        async with self._sessions.begin() as session:
            for name, value in options.items():
                await session.merge(
                    PluginSetting(
                        kind=kind,
                        plugin=plugin,
                        name=name,
                        value_encrypted=self._fernet.encrypt(value.encode()),
                        updated_at=utcnow(),
                    )
                )
