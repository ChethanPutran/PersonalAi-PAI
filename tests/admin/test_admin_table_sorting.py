"""ISS-0382: the admin Events log and data tables could not be sorted, and the Events filter searched only the events
already loaded. These static checks keep the wiring in place; the behaviour is node-tested
(tests/admin/js/table_sort.test.mjs, history.test.mjs)."""

from pathlib import Path

STATIC = Path(__file__).resolve().parents[2] / "src" / "pai" / "api" / "admin" / "static"


def _read(rel: str) -> str:
    return (STATIC / rel).read_text(encoding="utf-8")


def test_every_view_gets_sortable_tables() -> None:
    main = _read("js/main.js")
    assert "import { enableTableSorting } from './table_sort.js';" in main
    assert "enableTableSorting(document.getElementById('view'))" in main
    # Phone cell labels come from the header label, not the button text with its arrow.
    assert "th.dataset.sortLabel" in main


def test_events_has_sort_headers_and_searches_history() -> None:
    events = _read("js/views/events.js")
    assert "sortEvents(" in events
    assert "role: 'columnheader'" in events
    assert "aria-sort" in events
    assert "/admin/events/history" in events and "text" in events


def test_sort_controls_are_styled_with_tokens() -> None:
    css = _read("css/views.css")
    assert ".ev.ev-head" in css
    assert ".th-sort .sort-mark" in css
