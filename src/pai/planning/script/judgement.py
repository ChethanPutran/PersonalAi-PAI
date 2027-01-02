"""Notices a script that answers a question of judgement by searching for a word (PAI-ORCH-044, section 7).

"Which log has the most serious problem" cannot be told from how often ``ERROR`` stands in it. Such a script works and is
wrong, and nothing later would show it. So the model is told once that it can read the texts itself with ``more(...)``.
Only told: it may have a reason, and a script that comes back the same is taken. The same for a question that already holds
its answer: "Which invoice is meant? (e.g. inv-002.txt)", asked after the invoices were read.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Collection, Iterable

from pai.planning.models import TaskSpec
from pai.planning.script.language import ASK
from pai.planning.script.program import NameKind, Program
from pai.security.risk.effects import CapabilityEffect, effect_of

#: Words of a goal that ask for a judgement about what something says (English, like the other checks of goals).
_JUDGEMENT = re.compile(
    r"\b(?:worst|best|better|worse|odd|strange|suspicious|unusual|interesting|wrong|serious|important|urgent|critical"
    r"|relevant|useful|promising|convincing)\b",
    re.IGNORECASE,
)
#: A goal with a condition of its own: that nothing had to be done is then an answer.
_CONDITION = re.compile(r"\b(?:if|when|whenever|unless|in case|only|any)\b", re.IGNORECASE)
_SEARCHING_TOOLS = ("grep", "grep_count", "grep_groups")
_SEARCHING_METHODS = frozenset({"count", "find", "index"})
_PATTERN_FIRST = "re."
#: A name as files, containers and hosts have it, and no word of a sentence has.
_NAME = re.compile(r"\w+(?:[-_.]\w+)+")
_WORD = re.compile(r"[^\W\d_]{3,}")


def invented_criterion(program: Program, said: str) -> tuple[str, int] | None:
    """The text a script searches for although the user never said it, and its line; ``None`` when there is none or the
    goal asks for no judgement. ``said``: the goal and the conversation."""
    if not _JUDGEMENT.search(said):
        return None
    known = said.casefold()
    for node in ast.walk(program.tree):
        text = _searched_text(program, node)
        if text is not None and any(word.casefold() not in known for word in _WORD.findall(text)):
            return text, getattr(node, "lineno", 1)
    return None


def chose_nothing(tasks: Iterable[TaskSpec], not_needed: Collection[str], goal: str) -> bool:
    """Whether a script would change something and came to none of it, though the goal names no condition. Mostly it then
    looked for a name or word the thing does not have. ``not_needed``: the steps it did not come to."""
    changing = [
        task.id for task in tasks if effect_of(task.capability or "", task.parameters) is not CapabilityEffect.READS
    ]
    return bool(changing) and not _CONDITION.search(goal) and all(step in not_needed for step in changing)


def answer_in_question(program: Program, results: str) -> tuple[str, int] | None:
    """The one name of ``results`` that the script's question to the user holds, and its line. With two names it is a
    choice, without any the user is really asked something."""
    for node in ast.walk(program.tree):
        reference = program.references.get(node.func) if isinstance(node, ast.Call) else None
        if reference is None or reference.name != ASK:
            continue
        texts = [part.value for part in ast.walk(node) if isinstance(part, ast.Constant) and isinstance(part.value, str)]
        known = {name for text in texts for name in _NAME.findall(text)} & set(_NAME.findall(results))
        if len(known) == 1:
            return known.pop(), getattr(node, "lineno", 1)
    return None


def _searched_text(program: Program, node: ast.AST) -> str | None:
    """The text written out in ``"x" in text``, ``text.count("x")``, ``re.search("x", text)`` or ``grep("x", path)``."""
    if isinstance(node, ast.Compare):
        return _text(node.left) if isinstance(node.ops[0], ast.In | ast.NotIn) else None
    if not isinstance(node, ast.Call):
        return None
    reference = program.references.get(node.func)
    if reference is None:
        is_search = isinstance(node.func, ast.Attribute) and node.func.attr in _SEARCHING_METHODS
    elif reference.kind is NameKind.TOOL:
        is_search = reference.name.rpartition(".")[2] in _SEARCHING_TOOLS
    else:
        is_search = reference.name.startswith(_PATTERN_FIRST)
    if not is_search:
        return None
    named = [keyword.value for keyword in node.keywords if keyword.arg == "pattern"]
    return _text(next(iter([*named, *node.args]), None))


def _text(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


__all__ = ["answer_in_question", "chose_nothing", "invented_criterion"]
