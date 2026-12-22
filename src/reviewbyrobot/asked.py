"""Who asked for something, and answering them."""

from __future__ import annotations

import logging

from pydantic import BaseModel

from reviewbyrobot.domain import CommentRef, PullRequestRef
from reviewbyrobot.plugins.interfaces import Forge, PluginError

log = logging.getLogger(__name__)


class Asked(BaseModel):
    by: str = ""  # their account on the forge, or empty for whoever is signed in to the web UI
    text: str  # what they wrote, or what they pressed on the report
    comment: CommentRef | None = None  # where they wrote it
    note: str = ""  # what they added to it, for the agent

    @property
    def who(self) -> str:
        return self.by or "someone who runs this reviewer"

    async def answer(self, forge: Forge, ref: PullRequestRef, text: str) -> None:
        """Never raises: the work is done, and doing it again would be worse than saying nothing."""
        quoted = "\n".join(f"> {line}" for line in self.text.splitlines())
        name = f"@{self.by} " if self.by else ""
        body = f"{quoted}\n\n{name}{text}"
        try:
            await (forge.reply(self.comment, body) if self.comment else forge.comment(ref, body))
        except PluginError as exc:
            log.warning("could not answer on %s#%s: %s", ref.repo.full_name, ref.number, exc)
