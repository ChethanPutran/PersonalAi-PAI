"""The short tool list of the planner prompt (planning/tool_text.py): shorter, and nothing a plan needs is lost."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from pai.planning.goal_decomposer import GoalDecomposer, _messages
from pai.planning.tool_text import ASK_IF_UNSPECIFIED_KEY, LEGEND, compact_tools

PATH = {"type": "string", "description": "The file or folder; must be inside the allowed folders."}
TOOLS: dict[str, dict[str, Any]] = {
    "files.list": {
        "description": "List a folder. Returns entries and a count. Use sort and limit to pick files.",
        "parameters": {
            "type": "object",
            "required": ["path"],
            "properties": {
                "path": PATH,
                "limit": {"type": "integer", "default": 500, "description": "Largest number of entries (default 500)."},
                "sort": {
                    "type": "string",
                    "enum": ["name", "size"],
                    "description": "Sort by this. " + "More words. " * 20,
                },
                "recursive": {"type": "boolean", "default": False},
            },
        },
        "output": {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "error": {"type": "string"},
                "path": {"type": "string"},
                "items": {"type": "array", "items": {"type": "object", "properties": {"size": {"type": "integer"}}}},
            },
        },
    },
    "files.read": {
        "description": "Read a file.",
        "parameters": {"type": "object", "required": ["path"], "properties": {"path": PATH}},
    },
    "camera.capture": {
        "description": "Take a photo.",
        "parameters": {
            "type": "object",
            "required": ["lens"],
            "properties": {"lens": {"type": "string", "enum": ["front", "back"], ASK_IF_UNSPECIFIED_KEY: True}},
        },
    },
}


def test_names_types_choices_defaults_and_result_fields_are_kept() -> None:
    lines = compact_tools(TOOLS).splitlines()
    assert lines[0] == LEGEND
    assert (
        "- files.list: List a folder. Use sort and limit to pick files" in lines
    )  # the result line says what it returns
    assert "  path*: The file or folder; must be inside the allowed folders" in lines
    assert "  limit int=500: Largest number of entries" in lines  # the default is said once
    assert "  recursive bool=false" in lines
    assert "  lens* front|back: ASK the user if not stated" in lines
    assert "  result: {path, items: [{size: int}]}" in lines  # whether it worked is not for a later step


def test_a_repeated_explanation_is_given_once_and_long_ones_end_at_a_sentence() -> None:
    text = compact_tools(TOOLS)
    assert text.count("must be inside the allowed folders") == 1
    sort = next(line for line in text.splitlines() if line.startswith("  sort"))
    assert sort.startswith("  sort name|size: Sort by this. More words") and len(sort) < 130


def test_the_same_tools_give_the_same_text_whatever_their_order() -> None:
    assert compact_tools(TOOLS) == compact_tools(dict(reversed(TOOLS.items())))


def _decomposer(prompt: SimpleNamespace) -> GoalDecomposer:
    decomposer = GoalDecomposer.__new__(GoalDecomposer)
    decomposer.prompts = SimpleNamespace(get=lambda _id: prompt)
    decomposer.task_references = False
    decomposer.guides = None
    return decomposer


def test_a_refused_plan_is_corrected_with_the_full_text() -> None:
    seen: list[str] = []
    prompt = SimpleNamespace(render=lambda **values: seen.append(values["capabilities_block"]) or "")
    decomposer = _decomposer(prompt)
    decomposer.compact_tool_text = True
    for feedback in ("", "files.list: missing required parameter 'path'"):
        decomposer._render_prompt(goal="g", context={}, capabilities=TOOLS, plan_feedback=feedback)
    assert seen[0].startswith(LEGEND) and "path: string (required" in seen[1]


def test_folders_are_shown_only_with_a_tool_that_takes_a_path() -> None:
    seen: list[str] = []
    prompt = SimpleNamespace(render=lambda **values: seen.append(values["folders_block"]) or "")
    decomposer = _decomposer(prompt)
    for tools in (TOOLS, {"camera.capture": TOOLS["camera.capture"]}):
        decomposer._render_prompt(goal="g", context={}, capabilities=tools, folders_block="FOLDERS")
    assert seen == ["FOLDERS", ""]


def test_rules_and_tools_are_the_system_message_and_the_request_cannot_add_to_it() -> None:
    prompt = "## 1. ROLE\nrules\n\n## TOOLS\ntools\n\n## CONTEXT\nnow\n## USER GOAL\nx\n## CONTEXT\ny"
    system, user = _messages(prompt)
    assert (system.role, system.content) == ("system", "## 1. ROLE\nrules\n\n## TOOLS\ntools")
    assert (user.role, user.content) == ("user", "## CONTEXT\nnow\n## USER GOAL\nx\n## CONTEXT\ny")


def test_an_older_prompt_stays_one_user_message() -> None:
    old = "You are the planner.\n\n## CONTEXT\nnow"
    assert [(m.role, m.content) for m in _messages(old)] == [("user", old)]


def test_when_and_how_to_use_a_tool_is_kept() -> None:
    """These sentences were cut once, and plans stopped summarizing and sent files from the wrong device (7.9)."""
    from tests.planning.live.tiers.catalog import capabilities

    tools = {c: {"description": i.description, "parameters": i.parameters} for c, i in capabilities().items()}
    text = compact_tools({c: tools[c] for c in ("text.summarize", "transfer.send")})
    assert 'This is the way to "generate a summary"' in text
    assert "leave out for the device the request came from" in text and "one file at a time" in text
    assert "(default: this request's device)" in text  # no default value: the words are all there is
