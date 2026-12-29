"""The long admin lists fit the window: only their rows scroll, the head stays (ISS-0459).

The look itself was checked in a browser; this keeps each view on the shared layout classes of ``css/views.css``.
"""

from pathlib import Path

import pytest

STATIC = Path(__file__).parents[2] / "src" / "pai" / "api" / "admin" / "static"


@pytest.mark.parametrize("view", ["alltasks", "events", "plugins", "audit", "alerts", "traces"])
def test_a_list_view_uses_the_shared_fit_layout(view: str) -> None:
    source = (STATIC / "js" / "views" / f"{view}.js").read_text(encoding="utf-8")
    assert "'page fit" in source and "fit-card" in source and "fit-scroll" in source


def test_only_the_rows_scroll() -> None:
    css = (STATIC / "css" / "views.css").read_text(encoding="utf-8")
    assert ".page.fit .fit-scroll { flex: 1 1 0; min-height: 0; overflow: auto; }" in css
