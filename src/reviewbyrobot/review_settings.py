"""What to review, and how: the settings people change in the web UI.

There is one set of defaults, and one set per repository that may override parts of it.
A repository is only reviewed once someone switches it on, because a forge connection often
covers a whole organization.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any, NamedTuple, Protocol

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from reviewbyrobot.db.models import ReviewSettingsRow, SkillFileRow, SkillRow, utcnow
from reviewbyrobot.domain import RepoRef, Skill

DEFAULTS = ""  # the scope of the defaults. A repository's is "forge:owner/name".
CUSTOM = "custom"  # the category of findings that the user's own instructions ask for
MAX_TEXT = 50_000
SKILL_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


class InvalidSettings(ValueError):
    """The message is meant for the person who filled in the form."""


class Kind(StrEnum):
    BUG = "bug"
    SECURITY = "security"
    PERFORMANCE = "performance"
    TESTS = "tests"
    MAINTAINABILITY = "maintainability"
    STYLE = "style"
    DOCS = "docs"


class KindInfo(NamedTuple):
    label: str
    looks_for: str  # shown to people, and part of the agent's instructions


KINDS: dict[Kind, KindInfo] = {
    Kind.BUG: KindInfo(
        "Bugs", "wrong behaviour, broken edge cases, missing error handling that will bite"
    ),
    Kind.SECURITY: KindInfo(
        "Security", "injection, missing permission checks, leaked secrets, unsafe defaults"
    ),
    Kind.PERFORMANCE: KindInfo(
        "Performance", "queries in loops, unbounded work, anything that gets slow with real data"
    ),
    Kind.TESTS: KindInfo("Tests", "changed behaviour that no test covers, tests that can't fail"),
    Kind.MAINTAINABILITY: KindInfo(
        "Maintainability", "needless complexity, duplicated logic, misleading structure"
    ),
    Kind.STYLE: KindInfo("Style", "naming and formatting that doesn't match the code around it"),
    Kind.DOCS: KindInfo("Docs", "documentation and comments that are missing or no longer true"),
}


class Pickiness(StrEnum):
    SERIOUS = "serious"
    BALANCED = "balanced"
    EVERYTHING = "everything"


class PickinessInfo(NamedTuple):
    label: str
    description: str
    min_severity: int
    min_confidence: int


PICKINESS: dict[Pickiness, PickinessInfo] = {
    Pickiness.SERIOUS: PickinessInfo(
        "Only serious problems", "Things you would stop a release for, and only when sure.", 60, 70
    ),
    Pickiness.BALANCED: PickinessInfo(
        "Balanced", "Things worth fixing before merging. No nitpicks.", 30, 50
    ),
    Pickiness.EVERYTHING: PickinessInfo(
        "Everything", "Also small things, and things that only might be wrong.", 0, 20
    ),
}


class Autofix(StrEnum):
    OFF = "off"
    SERIOUS = "serious"
    ALL = "all"


class AutofixInfo(NamedTuple):
    label: str
    description: str
    min_severity: int
    min_confidence: int


SURE = 85  # out of 100: the confidence that a fix nobody asked for needs
SERIOUS = 60  # out of 100, for the severity

AUTOFIX: dict[Autofix, AutofixInfo] = {
    Autofix.OFF: AutofixInfo("Never", "Every finding waits for your reply.", 101, 101),
    Autofix.SERIOUS: AutofixInfo(
        "Serious problems it is sure about",
        f"At least {SURE}% confidence and a severity of {SERIOUS} or more out of 100. "
        "The rest waits for your reply.",
        SERIOUS,
        SURE,
    ),
    Autofix.ALL: AutofixInfo(
        "Everything it is sure about",
        f"At least {SURE}% confidence, whatever the severity. The rest waits for your reply.",
        0,
        SURE,
    ),
}


class ReviewSettings(BaseModel):
    """One scope's settings as stored. `None` means: whatever the defaults say."""

    model_config = ConfigDict(extra="ignore")

    enabled: bool = False  # for repositories only
    pickiness: Pickiness | None = None
    kinds: list[Kind] | None = None
    instructions: str = Field(default="", max_length=MAX_TEXT)
    ignore_default_instructions: bool = False
    autofix: Autofix | None = None
    resolve_conflicts: bool | None = None
    explain: bool | None = None
    explore: bool | None = None
    skills: dict[str, bool] = {}  # by name, where it differs from the skill's own default


BUILT_IN = ReviewSettings(
    pickiness=Pickiness.BALANCED,
    kinds=[Kind.BUG, Kind.SECURITY, Kind.PERFORMANCE],
    # These push to people's branches, so someone has to want that.
    autofix=Autofix.OFF,
    resolve_conflicts=False,
    explain=True,
    explore=True,
)


class Judged(Protocol):
    """A finding, as far as these settings care."""

    category: str
    severity: int
    confidence: int


class Policy(BaseModel):
    """What applies to one repository, with the defaults filled in."""

    enabled: bool = False
    pickiness: Pickiness = Pickiness.BALANCED
    kinds: list[Kind] = BUILT_IN.kinds or []
    instructions: str = ""
    autofix: Autofix = Autofix.OFF
    resolve_conflicts: bool = False
    explain: bool = True
    explore: bool = True
    skills: list[Skill] = []

    @property
    def categories(self) -> list[str]:
        custom = self.instructions or self.skills or not self.kinds
        return [*(k.value for k in self.kinds), *([CUSTOM] if custom else [])]

    def wants(self, finding: Judged) -> bool:
        """Whether to post it. The agent is told these limits too, but doesn't always obey."""
        limits = PICKINESS[self.pickiness]
        if finding.category not in self.categories or finding.confidence < limits.min_confidence:
            return False
        # What people ask for in their own words is worth reporting however small it is.
        return finding.category == CUSTOM or finding.severity >= limits.min_severity

    def fixes(self, severity: int, confidence: int) -> bool:
        """Whether to fix a finding without being asked."""
        limits = AUTOFIX[self.autofix]
        return severity >= limits.min_severity and confidence >= limits.min_confidence


def _first(*choices: bool | None) -> bool:
    return next((c for c in choices if c is not None), False)


def resolve(defaults: ReviewSettings, own: ReviewSettings, skills: list[SkillRow]) -> Policy:
    texts = [own.instructions]
    if not own.ignore_default_instructions:
        texts.insert(0, defaults.instructions)
    kinds = own.kinds if own.kinds is not None else defaults.kinds
    return Policy(
        enabled=own.enabled,
        pickiness=own.pickiness or defaults.pickiness or Pickiness.BALANCED,
        kinds=kinds if kinds is not None else BUILT_IN.kinds or [],
        instructions="\n\n".join(t.strip() for t in texts if t.strip()),
        autofix=own.autofix or defaults.autofix or Autofix.OFF,
        resolve_conflicts=_first(own.resolve_conflicts, defaults.resolve_conflicts),
        explain=_first(own.explain, defaults.explain, BUILT_IN.explain),
        explore=_first(own.explore, defaults.explore, BUILT_IN.explore),
        skills=[
            Skill(
                name=s.name,
                description=s.description,
                content=s.content,
                files={f.path: f.content for f in s.files},
            )
            for s in skills
            if own.skills.get(s.name, s.on_by_default)
        ],
    )


def skill_slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def parse_skill(name: str, description: str, content: str, *, fallback_name: str = "") -> Skill:
    """Accepts a whole SKILL.md as the content: what its header says fills the empty fields."""
    content = content.replace("\r\n", "\n").strip()
    if header := re.match(r"---\n(.*?)\n---(?:\n|$)", content, re.DOTALL):
        try:
            fields: Any = yaml.safe_load(header[1])
        except yaml.YAMLError as exc:
            raise InvalidSettings("The header between the --- lines is not valid YAML.") from exc
        if isinstance(fields, dict):
            name = name or str(fields.get("name") or "")
            # A header is only there when a whole file was just pasted, so it is the newer one.
            description = str(fields.get("description") or description)
            content = content[header.end() :].strip()
    name = name or fallback_name
    name, description = name.strip(), " ".join(description.split())
    if not SKILL_NAME.fullmatch(name) or len(name) > 64:
        raise InvalidSettings(
            "Give the skill a name of up to 64 lowercase letters, digits and single hyphens."
        )
    if name in ("new", "upload"):  # these pages exist already
        raise InvalidSettings(f"Choose another name than “{name}”.")
    if not description or len(description) > 1024:
        raise InvalidSettings("Describe when to use the skill, in at most 1,024 characters.")
    if not content or len(content) > MAX_TEXT:
        raise InvalidSettings(f"Write the skill's instructions, at most {MAX_TEXT:,} characters.")
    return Skill(name=name, description=description, content=content)


class ReviewSettingsStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @staticmethod
    def scope(repo: RepoRef) -> str:
        return f"{repo.forge}:{repo.full_name.lower()}"

    async def all(self) -> dict[str, ReviewSettings]:
        async with self._sessions() as session:
            rows = await session.scalars(select(ReviewSettingsRow))
            return {row.scope: ReviewSettings.model_validate(row.data) for row in rows}

    async def get(self, scope: str) -> ReviewSettings:
        async with self._sessions() as session:
            row = await session.get(ReviewSettingsRow, scope)
        if row is not None:
            return ReviewSettings.model_validate(row.data)
        return BUILT_IN if scope == DEFAULTS else ReviewSettings()

    async def save(self, scope: str, settings: ReviewSettings) -> None:
        async with self._sessions.begin() as session:
            await session.merge(
                ReviewSettingsRow(
                    scope=scope, data=settings.model_dump(mode="json"), updated_at=utcnow()
                )
            )

    async def policy(self, repo: RepoRef) -> Policy:
        return resolve(
            await self.get(DEFAULTS), await self.get(self.scope(repo)), await self.skills()
        )

    async def enabled(self, repo: RepoRef) -> bool:
        return (await self.get(self.scope(repo))).enabled

    async def set_enabled(self, repo: RepoRef, enabled: bool) -> None:
        settings = await self.get(self.scope(repo))
        await self.save(self.scope(repo), settings.model_copy(update={"enabled": enabled}))

    async def skills(self) -> list[SkillRow]:
        async with self._sessions() as session:
            return list(await session.scalars(select(SkillRow).order_by(SkillRow.name)))

    async def skill(self, name: str) -> SkillRow | None:
        async with self._sessions() as session:
            return await session.get(SkillRow, name)

    async def upload_skill(self, skill: Skill) -> bool:
        """Add a skill, or replace the one with its name, files included. Who uses it stays as it
        was. Returns whether it is new."""
        async with self._sessions.begin() as session:
            row = await session.get(SkillRow, skill.name)
            new = row is None
            row = row or SkillRow(name=skill.name, on_by_default=True)
            row.description, row.content = skill.description, skill.content
            row.updated_at = utcnow()
            old = {f.path: f for f in row.files}
            row.files = [old.get(path) or SkillFileRow(path=path) for path in skill.files]
            for file in row.files:
                file.content = skill.files[file.path]
            session.add(row)
        return new

    async def save_skill(self, skill: Skill, *, on_by_default: bool, new: bool) -> None:
        """Save what the form has. That leaves the skill's other files alone."""
        async with self._sessions.begin() as session:
            row = await session.get(SkillRow, skill.name)
            if new and row is not None:
                raise InvalidSettings(f"There is already a skill named {skill.name}.")
            row = row or SkillRow(name=skill.name)
            row.description, row.content = skill.description, skill.content
            row.on_by_default, row.updated_at = on_by_default, utcnow()
            session.add(row)

    async def delete_skill(self, name: str) -> None:
        async with self._sessions.begin() as session:
            if skill := await session.get(SkillRow, name):
                await session.delete(skill)
            for row in await session.scalars(select(ReviewSettingsRow)):
                # Otherwise a later skill with the same name would inherit these choices.
                if name in row.data.get("skills", {}):
                    kept = {k: v for k, v in row.data["skills"].items() if k != name}
                    row.data = {**row.data, "skills": kept}


def settings_from_form(form: dict[str, list[str]], *, enabled: bool) -> ReviewSettings:
    def one(name: str) -> str:
        return form.get(name, [""])[0]

    try:
        return ReviewSettings(
            enabled=enabled,
            pickiness=one("pickiness") or None,  # type: ignore[arg-type]
            kinds=form.get("kinds", []) if one("own_kinds") else None,  # type: ignore[arg-type]
            instructions=one("instructions").replace("\r\n", "\n").strip(),
            ignore_default_instructions=bool(one("ignore_default_instructions")),
            autofix=one("autofix") or None,  # type: ignore[arg-type]
            resolve_conflicts=one("resolve_conflicts") or None,  # type: ignore[arg-type]
            explain=one("explain") or None,  # type: ignore[arg-type]
            explore=one("explore") or None,  # type: ignore[arg-type]
            skills={
                key.removeprefix("skill:"): values[0] == "on"
                for key, values in form.items()
                if key.startswith("skill:") and values[0] in ("on", "off")
            },
        )
    except ValidationError as exc:
        if any(e["loc"] == ("instructions",) for e in exc.errors()):
            raise InvalidSettings(
                f"The instructions are too long: at most {MAX_TEXT:,} characters."
            ) from exc
        raise InvalidSettings("Something in the form isn't a valid choice.") from exc
