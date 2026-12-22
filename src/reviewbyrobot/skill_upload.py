"""Reading skills from an uploaded zip or SKILL.md."""

from __future__ import annotations

import io
import zipfile
import zlib
from pathlib import PurePosixPath

from reviewbyrobot.domain import Skill
from reviewbyrobot.review_settings import InvalidSettings, parse_skill, skill_slug

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_UNPACKED_BYTES = 20 * 1024 * 1024
MAX_FILES = 200
JUNK = {"__MACOSX", ".DS_Store", "Thumbs.db", ".git", "__pycache__"}


def _text(name: str, data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidSettings(f"{name} isn't a text file.") from exc


def _unpack(data: bytes) -> dict[PurePosixPath, bytes]:
    files: dict[PurePosixPath, bytes] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = [e for e in archive.infolist() if not e.is_dir()]
            entries = [e for e in entries if not JUNK & set(e.filename.split("/"))]
            # Nothing unpacks to more than the size it declares.
            if len(entries) > MAX_FILES or sum(e.file_size for e in entries) > MAX_UNPACKED_BYTES:
                raise InvalidSettings(
                    f"The zip is too large: at most {MAX_FILES} files and "
                    f"{MAX_UNPACKED_BYTES >> 20} MB unpacked."
                )
            for entry in entries:
                path = PurePosixPath(entry.filename)
                unsafe = path.is_absolute() or ".." in path.parts or "\\" in entry.filename
                if unsafe or len(entry.filename) > 255 or not entry.filename.isprintable():
                    raise InvalidSettings(f"The zip has a file with a bad path: {path}")
                files[path] = archive.read(entry)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
        raise InvalidSettings("That zip can't be read. It may be damaged or encrypted.") from exc
    return files


def read_skills(filename: str, data: bytes) -> list[Skill]:
    """A SKILL.md, or a zip with one or more skills: each folder that has a SKILL.md is one."""
    stem = PurePosixPath(filename.replace("\\", "/")).stem
    if not zipfile.is_zipfile(io.BytesIO(data)):
        if not filename.lower().endswith((".md", ".markdown", ".txt")):
            raise InvalidSettings("Upload a zip, or a SKILL.md.")
        fallback = "" if stem.lower() == "skill" else skill_slug(stem)
        return [parse_skill("", "", _text(filename, data), fallback_name=fallback)]

    files = _unpack(data)
    roots = sorted((p.parent for p in files if p.name == "SKILL.md"), key=lambda p: len(p.parts))
    # A SKILL.md further down inside a skill is one of that skill's files.
    roots = [r for r in roots if not any(o != r and r.is_relative_to(o) for o in roots)]
    if not roots:
        raise InvalidSettings("There is no SKILL.md in that zip.")
    skills = []
    for root in roots:
        content = _text(str(root / "SKILL.md"), files[root / "SKILL.md"])
        try:
            skill = parse_skill("", "", content, fallback_name=skill_slug(root.name or stem))
        except InvalidSettings as exc:
            raise InvalidSettings(f"{root / 'SKILL.md'}: {exc}") from exc
        others = {
            str(path.relative_to(root)): body
            for path, body in files.items()
            if path.is_relative_to(root) and path != root / "SKILL.md"
        }
        skills.append(skill.model_copy(update={"files": others}))
    if len({s.name for s in skills}) < len(skills):
        raise InvalidSettings("Two skills in that zip have the same name.")
    return skills
