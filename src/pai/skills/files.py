"""Built-in skills: ``<directory>/<slug>/SKILL.md`` (header and guidance) with ``steps.yaml`` (the steps; not in a guide).

They are files in the repository, read once at startup and never written. A broken file is logged and left out, so it
cannot stop the server; ``tests/skills`` checks every shipped one.
"""

from __future__ import annotations

from pathlib import Path

from loguru import logger
from pydantic import ValidationError

from pai.common.enums.skills import SkillSource
from pai.config.settings_admin import SettingsError, parse_yaml_dict
from pai.skills.models import Skill, slugify

SKILL_FILE = "SKILL.md"
STEPS_FILE = "steps.yaml"
BUILTIN_ID_PREFIX = "builtin."
_FENCE = "---"


class SkillFileError(ValueError):
    """A skill folder that cannot be read as a skill."""


def parse_skill(slug: str, skill_md: str, steps_yaml: str) -> Skill:
    """A built-in skill from the text of its two files (``steps_yaml`` is empty for a guide)."""
    head, fence, body = skill_md.removeprefix(_FENCE + "\n").partition(f"\n{_FENCE}")
    if not skill_md.startswith(_FENCE + "\n") or not fence:
        raise SkillFileError(f"{SKILL_FILE} must start with a header between two {_FENCE} lines")
    try:
        header = parse_yaml_dict(head, SKILL_FILE)
        steps = parse_yaml_dict(steps_yaml, STEPS_FILE) if steps_yaml else {}
        if slugify(str(header.get("name", ""))) != slug:  # one skill, one name to run it by
            raise SkillFileError(f"the folder must be called {slugify(str(header.get('name', '')))!r}")
        return Skill.model_validate(
            {
                **header,
                **steps,
                "id": BUILTIN_ID_PREFIX + slug,
                "slug": slug,
                "source": SkillSource.BUILTIN,
                "body": body.strip(),
            }
        )
    except (SettingsError, ValidationError) as err:
        raise SkillFileError(str(err)) from err


def load_builtin_skills(directory: Path) -> dict[str, Skill]:
    """slug -> skill for every readable skill folder of ``directory`` (empty when there is none)."""
    out: dict[str, Skill] = {}
    if not directory.is_dir():
        logger.warning("Skills: no built-in skills, {} is not a folder", directory)
        return out
    for folder in sorted(p for p in directory.iterdir() if (p / SKILL_FILE).is_file()):
        try:
            steps = folder / STEPS_FILE
            out[folder.name] = parse_skill(
                folder.name,
                (folder / SKILL_FILE).read_text(encoding="utf-8"),
                steps.read_text(encoding="utf-8") if steps.is_file() else "",
            )
        except (OSError, SkillFileError) as err:
            logger.error("Skills: built-in skill {} left out: {}", folder.name, err)
    return out
