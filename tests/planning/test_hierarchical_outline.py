"""The outline of the hierarchical strategy: shape checks, size and cycle limits, and what a revision may change."""

import pytest
from pydantic import ValidationError

from pai.planning.strategies.outline import (
    DROPPED_NOTE,
    MAX_STEP_GOAL_CHARS,
    OUTLINE_MIN_STEPS,
    DraftStep,
    Outline,
    OutlineDraft,
    OutlineError,
    OutlineProblem,
    OutlineRevision,
    OutlineStep,
    OutlineStepStatus,
    clip,
    outline_from_draft,
)

DONE, RUNNING, PENDING, FAILED = (
    OutlineStepStatus.DONE,
    OutlineStepStatus.RUNNING,
    OutlineStepStatus.PENDING,
    OutlineStepStatus.FAILED,
)


def draft(*steps):
    """steps: (id, goal, depends_on)"""
    return OutlineDraft(steps=[DraftStep(id=i, goal=g, depends_on=list(d)) for i, g, d in steps])


def chain(n=4):
    return outline_from_draft(
        draft(*[(i, f"step {i}", [i - 1] if i > 1 else []) for i in range(1, n + 1)]), max_steps=10
    )


def test_a_chain_is_numbered_in_order_and_starts_pending():
    o = chain(4)
    assert [s.id for s in o.steps] == [1, 2, 3, 4] and all(s.status is PENDING for s in o.steps)
    assert [s.id for s in o.ready()] == [1]


def test_model_ids_are_renumbered_and_dependencies_follow_them():
    o = outline_from_draft(draft(("a", "first", []), ("b", "second", ["a"]), ("c", "third", ["a", "b"])), max_steps=10)
    assert [s.id for s in o.steps] == [1, 2, 3] and o.steps[2].depends_on == [1, 2]


def test_string_ids_with_a_prefix_are_accepted_as_numbers():
    o = outline_from_draft(draft(("s1", "a", []), ("s2", "b", ["s1"]), ("s3", "c", ["s2"])), max_steps=10)
    assert o.steps[1].depends_on == [1]


@pytest.mark.parametrize(
    ("steps", "problem"),
    [
        ([(1, "a", []), (2, "b", [1])], OutlineProblem.TOO_FEW_STEPS),
        ([(i, f"s{i}", []) for i in range(1, 12)], OutlineProblem.TOO_MANY_STEPS),
        ([(1, "a", []), (2, "b", [9]), (3, "c", [])], OutlineProblem.UNKNOWN_DEPENDENCY),
        ([(1, "a", [1]), (2, "b", []), (3, "c", [])], OutlineProblem.SELF_DEPENDENCY),
        ([(1, "a", [3]), (2, "b", [1]), (3, "c", [2])], OutlineProblem.CYCLE),
        ([(1, "a", []), (2, "   ", [1]), (3, "c", [])], OutlineProblem.EMPTY_GOAL),
    ],
)
def test_an_outline_that_is_too_small_too_big_cyclic_or_dangling_is_refused_with_a_code(steps, problem):
    with pytest.raises(OutlineError) as err:
        outline_from_draft(draft(*steps), max_steps=10)
    assert err.value.problem is problem


def test_the_size_limit_is_the_configured_one_and_the_minimum_is_three():
    assert OUTLINE_MIN_STEPS == 3
    outline_from_draft(draft(*[(i, f"s{i}", []) for i in range(1, 6)]), max_steps=5)
    with pytest.raises(OutlineError):
        outline_from_draft(draft(*[(i, f"s{i}", []) for i in range(1, 7)]), max_steps=5)


def test_words_are_single_lined_and_clipped_and_a_capability_key_is_ignored():
    long = "x" * 1000
    d = OutlineDraft.model_validate(
        {
            "steps": [
                {"id": 1, "goal": f"line one\nline two {long}", "capability": "shell.exec", "parameters": {"c": "rm"}},
                {"id": 2, "goal": "b", "depends_on": [1]},
                {"id": 3, "goal": "c", "depends_on": [2]},
            ]
        }
    )
    o = outline_from_draft(d, max_steps=10)
    assert "\n" not in o.steps[0].goal and len(o.steps[0].goal) == MAX_STEP_GOAL_CHARS
    assert not hasattr(o.steps[0], "capability") and "shell.exec" not in o.model_dump_json()
    assert clip("  a \n b  ", 10) == "a b"


def test_ready_waits_for_every_dependency_and_lets_independent_steps_start_together():
    o = outline_from_draft(draft((1, "a", []), (2, "b", []), (3, "c", [1, 2])), max_steps=10)
    assert [s.id for s in o.ready()] == [1, 2]
    o.step(1).status = DONE
    assert [s.id for s in o.ready()] == [2]
    o.step(2).status = DONE
    assert [s.id for s in o.ready()] == [3]


def test_closure_is_the_transitive_dependencies_only():
    o = outline_from_draft(draft((1, "a", []), (2, "b", [1]), (3, "c", []), (4, "d", [2])), max_steps=10)
    assert o.closure(4) == [1, 2] and o.closure(3) == [] and o.closure(1) == []


def test_an_outline_loaded_from_a_record_is_checked_again():
    bad = chain(3).record()
    bad["steps"][0]["depends_on"] = [3]
    with pytest.raises(OutlineError) as err:
        Outline.model_validate(bad).check()
    assert err.value.problem is OutlineProblem.CYCLE


def test_a_step_cannot_be_given_an_unknown_status_or_an_empty_goal():
    with pytest.raises(ValidationError):
        OutlineStep(id=1, goal="")
    with pytest.raises(ValidationError):
        OutlineStep(id=1, goal="a", status="almost")


def test_view_marks_the_current_step_and_the_status_of_the_others():
    o = chain(3)
    o.step(1).status = DONE
    text = o.view(current={2})
    assert "1. [done] step 1" in text and "2. [CURRENT STEP] step 2 (needs 1)" in text and "3. [pending]" in text


# ------------------------------------------------------------------ revisions


def revision(*steps, unchanged=False):
    return OutlineRevision(
        unchanged=unchanged, steps=[DraftStep(id=i, goal=g, depends_on=list(d)) for i, g, d in steps]
    )


def test_a_revision_may_reword_drop_and_add_steps_that_have_not_started():
    o = chain(4)
    o.step(1).status = DONE
    new = o.revised(revision((2, "step two, reworded", [1]), (9, "a new step", [2]), (4, "step 4", [9])), max_steps=10)
    assert new.step(2).goal == "step two, reworded"
    assert new.step(3).status is OutlineStepStatus.SKIPPED and new.step(3).note == DROPPED_NOTE
    added = next(s for s in new.steps if s.goal == "a new step")
    assert added.id == 5 and added.depends_on == [2] and new.step(4).depends_on == [5]
    assert new.revisions == 1 and new.step(1).status is DONE


def test_a_revision_never_touches_a_step_that_started_or_finished():
    o = chain(3)
    o.step(1).status = DONE
    o.step(2).status = RUNNING
    for changed in (1, 2):
        with pytest.raises(OutlineError) as err:
            o.revised(revision((changed, "different", []), (3, "c", [changed])), max_steps=10)
        assert err.value.problem is OutlineProblem.FINISHED_STEP_CHANGED


def test_a_revision_cannot_wait_for_a_step_that_failed_or_was_skipped():
    o = chain(3)
    o.step(1).status = DONE
    o.step(2).status = FAILED
    with pytest.raises(OutlineError) as err:
        o.revised(revision((3, "c", [2])), max_steps=10)
    assert err.value.problem is OutlineProblem.DEPENDS_ON_DEAD_STEP


def test_a_revision_keeps_the_same_size_limit_and_refuses_cycles_and_unknown_dependencies():
    o = chain(3)
    o.step(1).status = DONE
    with pytest.raises(OutlineError) as err:
        o.revised(revision(*[(i, f"s{i}", [1]) for i in range(2, 12)]), max_steps=4)
    assert err.value.problem is OutlineProblem.TOO_MANY_STEPS
    with pytest.raises(OutlineError) as err:
        o.revised(revision((2, "b", [3]), (3, "c", [2])), max_steps=10)
    assert err.value.problem is OutlineProblem.CYCLE
    with pytest.raises(OutlineError) as err:
        o.revised(revision((2, "b", [77])), max_steps=10)
    assert err.value.problem is OutlineProblem.UNKNOWN_DEPENDENCY


def test_a_refused_revision_changes_nothing():
    o = chain(3)
    before = o.record()
    with pytest.raises(OutlineError):
        o.revised(revision((2, "b", [3]), (3, "c", [2])), max_steps=10)
    assert o.record() == before


def test_dropped_steps_do_not_count_against_the_size_limit():
    o = chain(4)
    o.step(1).status = DONE
    new = o.revised(revision((2, "b", [1])), max_steps=4)  # 3 and 4 dropped
    assert new.active_count() == 2 and len(new.steps) == 4
