"""`reviewbyrobot` command: runs the control plane, or a single review."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re

from reviewbyrobot.app import create_app, load_configured
from reviewbyrobot.config import Settings
from reviewbyrobot.db import make_engine, make_sessionmaker, run_migrations
from reviewbyrobot.domain import PullRequestRef, RepoRef
from reviewbyrobot.plugin_settings import PluginSettings
from reviewbyrobot.review import Reviewer


def pull_request(value: str) -> tuple[str, str, int]:
    match = re.fullmatch(r"(.+)/([^/#]+)#(\d+)", value)
    if not match:
        raise argparse.ArgumentTypeError("expected owner/name#number")
    return match[1], match[2], int(match[3])


async def review_once(owner: str, name: str, number: int) -> None:
    settings = Settings()
    run_migrations(settings.database_path)
    engine = make_engine(settings.database_path)
    sessions = make_sessionmaker(engine)
    saved = PluginSettings(sessions, settings.encryption_key)
    plugins = await load_configured(settings, saved)
    try:
        repo = RepoRef(forge=plugins.forge.name, owner=owner, name=name)
        ref = PullRequestRef(repo=repo, number=number)
        reviewer = Reviewer(sessions, plugins, settings.public_url, saved)
        review = await reviewer.review(ref, force=True)
        assert review is not None
        cost = f"${review.cost_usd:.2f}" if review.cost_usd is not None else "unknown"
        print(f"{review.summary}\n\n{len(review.findings)} findings, cost {cost}")
        for f in review.findings:
            print(f"- [{f.severity}/{f.confidence}] {f.file}:{f.line} {f.title}")
    finally:
        await plugins.aclose()
        await engine.dispose()


_SECRET = re.compile(r"(?<=[?&])(token|code|state)=[^&\s\"]*")
_PASS = re.compile(r"/agent/[^/?\s]+\.md")


class HideSecrets(logging.Filter):
    """Keeps what signs someone in out of the access log, which has every address that was asked
    for: the token of a sign-in link, the codes that a forge sends back, and the address that
    lets a coding agent read a report."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _PASS.sub("/agent/[hidden].md", _SECRET.sub(r"\1=[hidden]", arg))
                if isinstance(arg, str)
                else arg
                for arg in record.args
            )
        return True


def main() -> None:
    parser = argparse.ArgumentParser(prog="reviewbyrobot")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    commands = parser.add_subparsers(dest="command", metavar="{review}")
    once = commands.add_parser("review", help="review one pull request now, without a webhook")
    once.add_argument("pr", type=pull_request, metavar="owner/name#number")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs every request
    if args.command == "review":
        asyncio.run(review_once(*args.pr))
        return

    import uvicorn

    logging.getLogger("uvicorn.access").addFilter(HideSecrets())
    uvicorn.run(create_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
