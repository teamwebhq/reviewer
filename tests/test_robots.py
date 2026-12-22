from __future__ import annotations

import random
from importlib.resources import files

from reviewbyrobot.robots import FAMOUS, ROBOTS, names


def test_names_fit_and_differ() -> None:
    made = names(3000, random.Random(1))
    assert len(set(made)) == 3000
    assert max(map(len, made)) <= 34  # GitHub's limit for an App
    assert not any(code in name for name in made for code in FAMOUS)


def test_every_robot_has_its_pictures() -> None:
    folder = files("reviewbyrobot.web").joinpath("static", "robots")
    found = {file.name for file in folder.iterdir()}
    assert found == {f"{robot}.{kind}" for robot in ROBOTS for kind in ("svg", "png")}
