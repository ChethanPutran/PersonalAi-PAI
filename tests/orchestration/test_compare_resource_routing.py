import importlib.util
from pathlib import Path

_p = Path(__file__).resolve().parents[2] / "scripts" / "compare_resource_routing.py"


def _load():
    spec = importlib.util.spec_from_file_location("compare_resource_routing", _p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_scorer_reduces_poor_picks_and_is_deterministic():
    m = _load()
    a, b = m.compare(500, 1), m.compare(500, 1)
    assert a == b
    assert a["scorer_poor_picks"] < a["router_poor_picks"]
    assert 0 < a["changed"] < a["decisions"]


def test_config_enables_resource_routing():
    text = (Path(__file__).resolve().parents[2] / "config" / "config.yaml").read_text()
    assert 'resource_routing: "on"' in text
