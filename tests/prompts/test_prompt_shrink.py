"""Prompt shrinking (PAI-MEM-007): fixed order, stops once enough is saved, never touches the never-cut text."""

from __future__ import annotations

from dataclasses import dataclass

from pai.llm.breakdown import estimate_tokens
from pai.prompts.shrink import (
    cut_block,
    first_sentence,
    keep_last_lines,
    planner_steps,
    reply_steps,
    shorten_lines,
    shrink,
)

GOAL = "find the 3 largest log files and send them to my phone"
FEEDBACK = "PLAN CORRECTION: no step notifies the user"


def _caps(n):
    return {
        f"fam{i}.tool": {
            "description": f"Does thing {i}. " + "More detail about it. " * 20,
            "parameters": {"type": "object"},
        }
        for i in range(n)
    }


def _state(**over):
    st = {
        "shown": _caps(40),
        "minimal_shown": None,
        "history": "\n".join(f"user: {'word ' * 60}" for _ in range(10)),
        "memory": "\n".join(f"- remembered fact {i} " + "x" * 80 for i in range(40)),
    }
    st.update(over)
    return st


def _render(st):
    caps = "\n".join(f"- {cid}: {e['description']} {e['parameters']}" for cid, e in st["shown"].items())
    return f"RULES\nGOAL: {GOAL}\n{FEEDBACK}\nCAPS\n{caps}\nHISTORY\n{st['history']}\nMEMORY\n{st['memory']}"


def test_stops_as_soon_as_enough_is_saved_and_keeps_the_order():
    st = _state()
    full = estimate_tokens(_render(st))
    res = shrink(st, planner_steps(), _render, need_tokens=300)
    assert res.reached and [c.step for c in res.cuts] == ["halve_history"]  # the first useful step was enough
    assert res.tokens_before - res.tokens_after >= 300 and res.tokens_before == full


def test_a_big_overage_goes_through_the_steps_in_order():
    st = _state()
    res = shrink(st, planner_steps(), _render, need_tokens=10_000)
    steps = [c.step for c in res.cuts]
    assert steps == [
        s for s in ["halve_history", "last_history", "memory_1000", "memory_500", "short_descriptions"] if s in steps
    ]
    assert steps[0] == "halve_history" and steps[-1] == "short_descriptions"


def test_widened_capabilities_go_back_to_the_ranked_list_first():
    shown, minimal = _caps(40), None
    minimal = {k: shown[k] for k in list(shown)[:5]}
    res = shrink(_state(shown=shown, minimal_shown=minimal), planner_steps(), _render, need_tokens=200)
    assert [c.step for c in res.cuts] == ["drop_widened"] and set(res.state["shown"]) == set(minimal)


def test_the_never_cut_text_survives_every_step():
    res = shrink(_state(), planner_steps(), _render, need_tokens=10**6)
    out = _render(res.state)
    assert GOAL in out and FEEDBACK in out and out.startswith("RULES")
    assert set(res.state["shown"]) == set(_state()["shown"])  # no capability was dropped without a widen
    for _cid, entry in res.state["shown"].items():
        assert entry["parameters"] == {"type": "object"}  # schemas untouched, only prose shortened


def test_a_step_that_does_not_help_is_skipped_and_nothing_to_cut_is_reached_false():
    tiny = {"shown": {"a.b": {"description": "Short.", "parameters": {}}}, "history": "user: hi", "memory": ""}
    res = shrink(tiny, planner_steps(), _render, need_tokens=5000)
    assert not res.reached and res.cuts == () and res.state == tiny


def test_deterministic():
    a = shrink(_state(), planner_steps(), _render, need_tokens=2000)
    b = shrink(_state(), planner_steps(), _render, need_tokens=2000)
    assert a.cuts == b.cuts and a.state == b.state


def test_text_helpers():
    assert shorten_lines("a" * 400 + "\nshort", 150).split("\n")[0].endswith("…")
    assert keep_last_lines("1\n2\n3\n4\n5\n6", 4).split("\n") == ["[earlier messages omitted]", "3", "4", "5", "6"]
    assert keep_last_lines("1\n2", 4) == "1\n2"
    cut = cut_block("line one\n" * 100, 200)
    assert cut.endswith("[shortened]") and len(cut) < 230
    assert first_sentence("Lists files. Also does more things.") == "Lists files."
    assert first_sentence("no stop " * 50).endswith("…")


@dataclass(frozen=True)
class _A:
    name: str
    text: str
    truncated: bool = False


def test_reply_steps_shorten_attachments_then_results_then_history_and_memory():
    st = {
        "attachments": [_A("a.txt", "z" * 30_000)],
        "results": [{"x": "y" * 3000}],
        "results_max": 4000,
        "history": "\n".join(f"user: m{i}" for i in range(10)),
        "memory": "m" * 800,
    }

    def render(s):
        from pai.orchestration.result_block import fit_json

        att = "".join(a.text for a in s["attachments"])
        res = fit_json(s["results"], s["results_max"])
        return f"GOAL\n{att}\n{res}\n{s['history']}\n{s['memory']}"

    res = shrink(st, reply_steps(), render, need_tokens=100_000)
    steps = [c.step for c in res.cuts]
    assert steps[0] == "attachments_6000" and "attachments_1500" in steps and "results_smaller" in steps
    assert all(a.truncated for a in res.state["attachments"])  # the reply is told the file is shortened
    assert steps.index("attachments_1500") < steps.index("results_smaller")


def test_the_running_summary_is_cut_after_everything_else_in_the_history():
    st = _state(summary="Goal: x\n" + "Entities: file " * 80)

    def render(s):
        return _render(s) + "\nSUMMARY\n" + s["summary"]

    res = shrink(st, planner_steps(), render, need_tokens=10**6)
    steps = [c.step for c in res.cuts]
    assert steps[-1] == "summary_500" and steps.index("last_history") < steps.index("summary_500")
    assert res.state["summary"].endswith("[summary shortened]")
    reply = shrink(
        {"history": "", "memory": "", "attachments": [], "results": None, "summary": "Goal: x\n" + "y " * 600},
        reply_steps(),
        lambda s: s["summary"],
        need_tokens=10**6,
    )
    assert [c.step for c in reply.cuts] == ["summary_500"]
