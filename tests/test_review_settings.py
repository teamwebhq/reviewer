from __future__ import annotations

from datetime import datetime

import pytest

from reviewbyrobot.db.models import SkillRow
from reviewbyrobot.review_settings import (
    BUILT_IN,
    InvalidSettings,
    Kind,
    Pickiness,
    ReviewSettings,
    parse_skill,
    resolve,
)


def skill(name: str, on: bool) -> SkillRow:
    return SkillRow(
        name=name, description="d", content="c", on_by_default=on, updated_at=datetime(2026, 1, 1)
    )


def test_a_repository_follows_the_defaults_until_it_differs() -> None:
    defaults = ReviewSettings(pickiness=Pickiness.SERIOUS, kinds=[Kind.DOCS], instructions="One.")
    skills = [skill("a", True), skill("b", False)]
    policy = resolve(defaults, ReviewSettings(), skills)
    assert (policy.pickiness, policy.kinds, policy.instructions, policy.enabled) == (
        Pickiness.SERIOUS,
        [Kind.DOCS],
        "One.",
        False,
    )
    assert [s.name for s in policy.skills] == ["a"]

    own = ReviewSettings(
        pickiness=Pickiness.EVERYTHING,
        kinds=[],
        instructions="Two.",
        ignore_default_instructions=True,
        skills={"a": False, "b": True, "gone": True},
    )
    policy = resolve(defaults, own, skills)
    assert (policy.pickiness, policy.kinds, policy.instructions) == (
        Pickiness.EVERYTHING,
        [],
        "Two.",
    )
    assert [s.name for s in policy.skills] == ["b"]
    assert policy.categories == ["custom"]


def test_built_in_defaults_have_no_custom_category() -> None:
    policy = resolve(BUILT_IN, ReviewSettings(), [])
    assert policy.categories == ["bug", "security", "performance"]


def test_a_whole_skill_file_can_be_pasted() -> None:
    text = (
        "---\r\nname: api-rules\r\ndescription: >\r\n  Use for\r\n  API code\r\n---\r\n\r\n# Hi\r\n"
    )
    parsed = parse_skill("", "", text)
    assert (parsed.name, parsed.description, parsed.content) == (
        "api-rules",
        "Use for API code",
        "# Hi",
    )


@pytest.mark.parametrize(
    ("name", "description", "content"),
    [
        ("../evil", "d", "c"),
        ("Upper", "d", "c"),
        ("new", "d", "c"),
        ("ok", "", "c"),
        ("ok", "d", "  "),
        ("ok", "d", "---\na: [\n---\nc"),
    ],
)
def test_bad_skills_are_refused(name: str, description: str, content: str) -> None:
    with pytest.raises(InvalidSettings):
        parse_skill(name, description, content)
