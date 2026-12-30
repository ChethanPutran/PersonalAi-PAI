"""The tools the planner prompt's own rules name, so that they are offered whenever those rules are shown.

The rules of a family are rendered when any of its tools is shown, and they name tools ("the errors in the 3 largest
logs is ONE `files.grep`"). A choice that keeps the family and drops that tool makes the prompt recommend something the
planner was not given: it uses it anyway, and the plan is made again (ISS-0491). Read from the rendered rules, so a new
prompt version needs no list kept beside it. Pure: no model, no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from pai.planning.capability_select import named_in
from pai.planning.llm_capability_select import family_of


class RuleTemplate(Protocol):
    """The planner prompt, as far as this module needs it."""

    def render(self, **variables: object) -> str: ...


def with_rule_tools[EntryT](
    shown: Mapping[str, EntryT],
    available: Mapping[str, EntryT],
    template: RuleTemplate,
    *,
    task_references: bool,
    staged: bool,
) -> dict[str, EntryT]:
    """``shown`` plus every available tool that the rules rendered for it name, within the families already shown.

    A tool of another family stays out: a rule that mentions one in passing ("a file made by `camera.capture`") is no
    reason to offer it."""
    families = {family_of(capability) for capability in shown}
    rules = template.render(
        families=sorted(families),
        task_references=task_references,
        staged_planning=staged,
        # what belongs to one request is left empty: only the rules are read, never the user's text. The chat ids are
        # always offered, so they need no name here either.
        chat_capability_id="",
        chat_ask_capability_id="",
        goal="",
        capabilities_block="",
        memory_block="",
        history_block="",
        is_retry=False,
        user_tz="",
        current_time="",
        source_device="",
    )
    named = {capability for capability in named_in([rules], available) if family_of(capability) in families}
    return {**shown, **{capability: available[capability] for capability in sorted(named - shown.keys())}}
