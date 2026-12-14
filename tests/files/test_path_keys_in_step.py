"""The backend and the device agent must agree on which parameter names are file paths.

A name the backend scopes but the device does not check (or the other way round) is a hole: a plugin using it passes one
layer's folder rules and skips the other's. The device package imports nothing from `pai`, so the lists are copies.
"""

from pai.files.targeting import PATH_PARAMETERS
from pai.security.scopes.filesystem import PATH_KEYS
from pai_device.path_policy import PATH_PARAMS


def test_backend_lists_agree():
    assert set(PATH_KEYS) == set(PATH_PARAMETERS)


def test_the_device_checks_every_path_name_the_backend_scopes():
    assert set(PATH_KEYS) <= set(PATH_PARAMS)


def test_the_device_has_no_path_name_the_backend_does_not_know():
    assert set(PATH_PARAMS) - {"paths"} <= set(PATH_KEYS)


def test_the_snake_case_spelling_is_covered_on_both_sides():
    assert "output_path" in PATH_KEYS and "output_path" in PATH_PARAMS
