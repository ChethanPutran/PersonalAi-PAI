"""A maps step may take a place from a search result: `destination` there is not a file parameter (ISS-0298)."""

from pai.planning.artifacts import file_reference_problem, is_path_like_param


def test_a_maps_destination_is_not_a_path():
    assert not is_path_like_param("maps.calculate_eta", "destination")
    assert file_reference_problem("maps.search_nearby", "maps.calculate_eta", "destination", "/results/0") is None


def test_a_file_capabilitys_destination_still_is_a_path():
    assert is_path_like_param("files.copy", "destination")
    assert is_path_like_param(None, "destination")
    problem = file_reference_problem("web.search", "files.copy", "destination", "/results/0")
    assert problem is not None and "names a file" in problem
