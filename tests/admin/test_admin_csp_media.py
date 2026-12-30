"""The admin panel may play the sound it fetched (voice samples, the speech test), and nothing else (ISS-0509)."""

import pytest

from pai.api.admin.static_app import CSP, TERMINAL_CSP


@pytest.mark.parametrize("policy", [CSP, TERMINAL_CSP])
def test_only_sound_the_page_fetched_itself_can_be_played(policy: str) -> None:
    directives = dict(part.strip().split(" ", 1) for part in policy.split(";"))
    assert directives["media-src"] == "blob:"
    assert directives["default-src"] == "'none'"
    assert directives["script-src"] == "'self'"
