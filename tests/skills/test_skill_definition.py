"""Skill text and files: placeholders, the linter and the built-in skills."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401  (registers the built-in families)
from pai.common.enums.skills import LintLevel
from pai.skills.files import SkillFileError, load_builtin_skills, parse_skill
from pai.skills.lint import LintContext, errors, lint
from pai.skills.models import SkillDraft
from pai.skills.placeholders import PlaceholderError, fill, problems
from pai.skills.run import build_launch

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 22, 9, 30, tzinfo=UTC)

OFFERED = {
    "web.search": {
        "parameters": {
            "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["query"],
        }
    },
    "notes.create": {
        "parameters": {"properties": {"title": {"type": "string"}, "body": {"type": "string"}}, "required": ["title"]}
    },
    "shell.exec": {"parameters": {"properties": {"command": {"type": "string"}}, "required": ["command"]}},
}
KNOWN = {*OFFERED, "docker.ps"}


def ctx(**changes) -> LintContext:
    return LintContext(
        **{
            "is_known": KNOWN.__contains__,
            "offered": OFFERED,
            "max_body_chars": 3000,
            "references_enabled": True,
            **changes,
        }
    )


def draft(*steps, **fields) -> SkillDraft:
    return SkillDraft.model_validate(
        {"name": "Weekly report", "description": "Prepares my weekly report.", "steps": list(steps), **fields}
    )


SEARCH = {"id": "find", "do": "web.search", "with": {"query": "gnn"}}


# ---------------------------------------------------------------- placeholders


def test_only_parameters_and_dates_are_filled_and_a_lone_placeholder_keeps_its_type():
    values = {"days": 7, "who": "dana"}
    assert fill("{{ days }}", values, NOW) == 7
    assert fill({"a": ["for {{ who }}", "{{ today - days }}"], "b": "{{today + 1}}"}, values, NOW) == {
        "a": ["for dana", "2026-12-15"],
        "b": "2026-12-23",
    }
    assert fill("{{ now }}", values, NOW) == "2026-12-22T09:30+00:00"


def test_a_value_holding_braces_stays_text():
    assert fill("hi {{ who }}", {"who": "{{ days }}", "days": 1}, NOW) == "hi {{ days }}"


@pytest.mark.parametrize(
    "text",
    ["{{ nope }}", "{{ who.__class__ }}", "{{ 1 + 1 }}", "{{ who - 3 }}", "{{ today - nope }}", "{{ open", "{{ }}"],
)
def test_anything_else_in_braces_is_a_problem(text):
    assert problems(text, {"who"})


def test_a_date_shift_needs_a_number():
    with pytest.raises(PlaceholderError, match="whole number"):
        fill("{{ today - days }}", {"days": "soon"}, NOW)


# ---------------------------------------------------------------- the linter


def test_a_sound_skill_has_no_findings():
    good = draft(
        {"id": "find", "do": "web.search", "with": {"query": "{{ topic }}", "limit": "{{ count }}"}},
        {"id": "save", "do": "notes.create", "with": {"title": "x", "body": {"$ref": {"task": "find"}}}},
        {"id": "more", "say": "Look at {{ topic }} once more"},
        parameters=[{"name": "topic", "required": True}, {"name": "count", "default": 5}],
    )
    assert lint(good, ctx()) == []


@pytest.mark.parametrize(
    ("steps", "says"),
    [
        ([{"id": "a", "do": "web.serch", "with": {"query": "x"}}], "no capability"),
        ([{"id": "a", "do": "web.search"}], "query"),
        ([{"id": "a", "do": "web.search", "with": {"query": "x", "limit": "many"}}], "limit"),
        ([{"id": "a", "do": "agent.start"}], "cannot use"),
        ([{"id": "a", "do": "schedule.create"}], "cannot use"),
        ([{"id": "a", "say": ""}], "needs words"),
        ([{"id": "a", "say": "x", "with": {"query": "x"}}], "fixed step"),
        ([{"id": "a", "say": "x {{ nope }}"}], "nope"),
        ([{"id": "a", "say": "x"}, {"id": "a", "say": "y"}], "same id"),
        ([{"id": "a", "say": "x", "after": ["b"]}, {"id": "b", "say": "y"}], "waits for itself"),
        ([{"id": "a", "say": "x", "after": ["zz"]}], "not a step"),
        (
            [SEARCH, {**SEARCH, "id": "b", "after": [], "with": {"query": {"$ref": {"task": "find"}}}}],
            "before this one",
        ),
        ([{"id": "w", "say": "x"}, {**SEARCH, "with": {"query": {"$ref": {"task": "w"}}}}], "fixed step can be read"),
        ([SEARCH, {"id": "b", "do": "shell.exec", "with": {"command": {"$ref": {"task": "find"}}}}], "cannot take"),
        ([{"id": "a", "say": "use key sk-abcdefghijklmnopqrstuvwxyz"}], "secrets"),
    ],
)
def test_the_linter_refuses(steps, says):
    found = errors(lint(draft(*steps), ctx()))
    assert any(says in issue.message for issue in found), found


def test_a_known_capability_that_is_offline_is_only_a_warning():
    found = lint(draft({"id": "a", "do": "docker.ps"}), ctx())
    assert [i.level for i in found] == [LintLevel.WARNING] and "not available" in found[0].message


def test_references_need_the_server_switch_and_long_guidance_is_refused():
    reading = draft(SEARCH, {"id": "b", "do": "notes.create", "with": {"title": {"$ref": {"task": "find"}}}})
    assert errors(lint(reading, ctx(references_enabled=False)))
    assert errors(lint(draft(SEARCH, body="x" * 300), ctx(max_body_chars=200)))


# ---------------------------------------------------------------- files


def test_every_shipped_skill_loads_and_can_be_launched():
    folder = ROOT / "skills"
    skills = load_builtin_skills(folder)
    assert set(skills) == {p.parent.name for p in folder.glob("*/SKILL.md")} and skills
    for slug, skill in skills.items():
        found = errors(lint(skill.draft(), ctx(is_known=lambda _c: True, offered={})))
        assert found == [], (slug, found)
        launch = build_launch(skill, {p.name: p.default or "x" for p in skill.parameters}, run_id="r", now=NOW)
        assert [s.goal for s in launch.steps] and "{{" not in launch.model_dump_json()


def test_a_broken_file_is_left_out_and_the_rest_load(tmp_path):
    for name, head in (("good", "---\nname: Good\n---\nhi"), ("bad", "no header")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "SKILL.md").write_text(head)
        (tmp_path / name / "steps.yaml").write_text("steps:\n  - {id: a, say: do it}\n")
    assert list(load_builtin_skills(tmp_path)) == ["good"]
    assert load_builtin_skills(tmp_path / "missing") == {}
    with pytest.raises(SkillFileError):
        parse_skill("x", "---\nname: X\nsurprise: 1\n---\n", "steps:\n  - {id: a, say: b}\n")
