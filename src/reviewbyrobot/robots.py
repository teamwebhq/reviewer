"""Names and pictures for the account that a reviewer comments with, to give it some character."""

from __future__ import annotations

import random

# The pictures are in web/static/robots: an SVG to show, and a PNG to upload.
ROBOTS = {
    "dome": "Dome",
    "scout": "Scout",
    "wheel": "Wheel",
    "sentry": "Sentry",
    "loader": "Loader",
    "trio": "Trio",
    "butler": "Butler",
    "tripod": "Tripod",
    "tracks": "Tracks",
    "block": "Block",
    "hover": "Hover",
    "barrel": "Barrel",
}

KINDS = (
    "Analyst Arbiter Archivist Assessor Auditor Automaton Bot Calculator Cartographer Clerk "
    "Curator Custodian Decoder Examiner Inspector Interpreter Lookout Mechanic Navigator Observer "
    "Operator Pathfinder Proofreader Ranger Scanner Scout Scribe Sentry Sleuth Surveyor Tester "
    "Tinkerer Warden Watcher"
).split()
NAMES = (
    "Axle Biscuit Bolt Bramble Button Cinder Clank Cobalt Copper Cricket Dizzy Dynamo Fidget "
    "Flint Gasket Gizmo Hazel Juniper Kettle Magnet Marble Mercury Nettle Noodle Nutmeg Piston "
    "Pepper Pickle Pixel Quartz Ratchet Rusty Solder Socket Spanner Sprocket Static Tango Thimble "
    "Tungsten Velcro Waffle Widget Zigzag"
).split()
LETTERS = "BDFGHJKLMNPQTUVWXYZ"  # without those that look like digits or like each other
FAMOUS = {"T3-M4", "HK-47", "HK-51", "M5-B2"}  # these belong to someone


def _designation(rng: random.Random) -> str:
    a, b = rng.sample(LETTERS, 2)
    d, e = rng.sample("23456789", 2)
    return rng.choice((f"{a}{d}-{b}{e}", f"{a}{b}-{d}{e}", f"{a}-{d}{e}{b}", f"{d}{a}-{e}{b}"))


def names(count: int, rng: random.Random | None = None) -> list[str]:
    """Different made-up names, such as "K7-X4 Inspector" and "Rusty QV-38". There are millions,
    so one is rarely taken."""
    rng = rng or random.Random()
    found: dict[str, None] = {}
    while len(found) < count:
        code = _designation(rng)
        if code not in FAMOUS:
            style = f"{code} {rng.choice(KINDS)}", f"{rng.choice(NAMES)} {code}"
            found[rng.choice(style)] = None
    return list(found)
