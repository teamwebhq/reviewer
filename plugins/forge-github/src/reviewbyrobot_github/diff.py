"""Which lines of a pull request GitHub accepts review comments on."""

from __future__ import annotations

import re

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def commentable_lines(patch: str) -> dict[int, int]:
    """Lines of the new version of a file that appear in its diff, each with the number of
    the hunk it is in. A multi-line comment has to stay within one hunk."""
    lines: dict[int, int] = {}
    hunk, current = 0, 0
    for row in patch.split("\n"):
        if match := _HUNK.match(row):
            hunk += 1
            current = int(match[1])
        elif hunk and row[:1] in ("+", " "):
            lines[current] = hunk
            current += 1
    return lines
