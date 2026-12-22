"""What can be acted on in a report, with the short names that people use for it: findings (F1),
problems from trying out the app (T1), and ideas for its interface (I1)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from reviewbyrobot.db.models import FindingRow, ReportSectionRow
from reviewbyrobot.findings import OPEN

FINDING, PROBLEM, IDEA = "finding", "problem", "idea"
_GROUPS = {"findings": FINDING, "problems": PROBLEM, "ideas": IDEA}
_FILLER = {"all", "and", "it", "of", "open", "please", "the", "them", "these", "everything"}
_NAME = r"[fti]\d+\b"
_NAMED = re.compile(rf"({_NAME}(?:[\s,]+(?:and\s+)?{_NAME})*)[\s,:.;-]*(.*)", re.I | re.S)


@dataclass(frozen=True)
class Item:
    name: str
    kind: str
    title: str
    detail: str
    where: str = ""  # a place in the code, or a page of the app
    picture: str | None = None
    origin: str | None = None  # recognizes what has no row of its own until someone asks for it
    row: FindingRow | None = None

    @property
    def status(self) -> str:
        return self.row.status if self.row else OPEN

    @property
    def fixed_in(self) -> str | None:
        return self.row.fixed_in if self.row else None


def _origin(kind: str, title: str, detail: str) -> str:
    return hashlib.sha256(f"{kind}\0{title}\0{detail}".encode()).hexdigest()[:32]


def items(
    findings: list[FindingRow], explored: ReportSectionRow | None, asked_for: list[FindingRow]
) -> list[Item]:
    """`findings` in the order in which they were found, so that names never change."""
    listed = [
        Item(f"F{n}", FINDING, f.title, f.body, f"{f.file}:{f.line}", row=f)
        for n, f in enumerate(findings, 1)
    ]
    data = explored.data if explored else {}
    wrong = [s for s in data.get("steps", []) if s["result"] != "works"]
    rows = {row.origin: row for row in asked_for}
    for letter, kind, found in (("T", PROBLEM, wrong), ("I", IDEA, data.get("suggestions") or [])):
        for n, entry in enumerate(found, 1):
            title, detail = entry["title"], entry["detail"]
            origin = _origin(kind, title, detail)
            where, picture = entry.get("where", ""), entry.get("picture")
            row = rows.get(origin)
            listed.append(Item(f"{letter}{n}", kind, title, detail, where, picture, origin, row))
    return listed


@dataclass(frozen=True)
class Wanted:
    """What `/reviewer fix …` asks for: items by name, groups of them, or something else."""

    names: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    note: str = ""
    task: str = ""


def parse(args: str) -> Wanted:
    args = args.strip()
    if named := _NAMED.fullmatch(args):
        names = re.findall(_NAME, named[1].upper(), re.I)
        return Wanted(names=tuple(dict.fromkeys(names)), note=named[2].strip())
    words = set(re.findall(r"[\w'-]+", args.lower())) - _FILLER
    if words <= set(_GROUPS):
        return Wanted(kinds=tuple(k for word, k in _GROUPS.items() if word in words) or (FINDING,))
    return Wanted(task=args)
