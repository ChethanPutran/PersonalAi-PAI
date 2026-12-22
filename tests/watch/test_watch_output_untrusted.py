"""watch.* results carry log-derived text, so they are NOT on the taint allow-list (ISS-0081)."""

from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.planning.taint import output_untrusted


def test_watch_results_are_untrusted():
    assert ALL_BUILTIN_PLUGINS  # importing the list registers every family's metadata
    for cap in ("watch.status", "watch.create", "watch.list", "watch.cancel"):
        assert output_untrusted(cap), cap
