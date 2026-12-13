"""GoalDecomposer._validate_params: the schema types it checks, and the ones it used to wave through."""

import pytest

from pai.planning.goal_decomposer import GoalDecomposer

check = GoalDecomposer._validate_params


def schema(**props):
    return {"properties": {k: {"type": t} for k, t in props.items()}}


@pytest.mark.parametrize(
    "t,bad",
    [
        ("number", "high"),
        ("number", True),  # a bool is not a number
        ("integer", True),  # nor an integer, though isinstance(True, int)
        ("array", "a,b"),
        ("array", {"a": 1}),
        ("object", ["a"]),
        ("object", "x"),
    ],
)
def test_a_value_of_the_wrong_type_is_refused(t, bad):
    with pytest.raises(ValueError, match="must be"):
        check("cap.x", {"p": bad}, schema(p=t))


@pytest.mark.parametrize(
    "t,good",
    [
        ("number", 3),
        ("number", 2.5),
        ("integer", 3),
        ("array", ["a"]),
        ("array", []),
        ("object", {"a": 1}),
        ("object", {}),
        ("boolean", False),
        ("string", "x"),
    ],
)
def test_a_value_of_the_right_type_passes(t, good):
    check("cap.x", {"p": good}, schema(p=t))


def test_a_null_value_is_left_to_the_default_not_refused():
    """_coerce_params turns None into the schema default (which may be null): that is 'unset', not a wrong type."""
    for t in ("number", "array", "object"):
        check("cap.x", {"p": None}, schema(p=t))


def test_unknown_parameters_and_untyped_schemas_are_still_left_to_the_plugin():
    check("cap.x", {"extra": [1]}, schema(p="string"))
    check("cap.x", {"p": [1]}, {"properties": {"p": {}}})
