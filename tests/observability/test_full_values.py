import re

import pytest

from pai.observability.redact import truncate
from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, set_tracer


@pytest.fixture(autouse=True)
def _restore_tracer():
    before = get_tracer()
    yield
    set_tracer(before)


def test_truncate_marker_has_ref_only_with_spill_and_is_not_cut_twice():
    long = "x" * 5000
    assert truncate(long).endswith("…[+1000]")
    cut = truncate(long, 4000, lambda t: "0123456789abcdef")
    assert cut.endswith("…[+1000, full:0123456789abcdef]")
    assert truncate(cut, 4000, lambda t: "ffffffffffffffff") == cut


async def test_cut_attribute_can_be_fetched_complete_and_is_redacted(tmp_path):
    store = TraceStore(persist_dir=str(tmp_path))
    tracer = Tracer(store)
    set_tracer(tracer)
    secret = "sk-abcdefghijklmnopqrstuvwx"
    big = ("line\n" * 2000) + secret
    with tracer.start_trace("run", trace_id="tr1"):
        with tracer.span("s") as sp:
            sp.set_attribute("payload", big)
    end = next(e for e in store.get_trace("tr1") if e.kind == "span.end")
    shown = end.attributes["payload"]
    m = re.search(r"full:([0-9a-f]{16})\]$", shown)
    assert m and len(shown) < len(big)  # the event itself stays short (one ref, not re-cut)
    full = store.get_blob("tr1", m.group(1))
    assert full.startswith("line\n") and len(full) > 4000 and secret not in full and "sk-***" in full


def test_blob_ids_are_validated(tmp_path):
    store = TraceStore(persist_dir=str(tmp_path))
    assert store.put_blob("../evil", "x") is None
    assert store.get_blob("tr", "../../etc/passwd") is None
    assert store.get_blob("tr", "0123456789abcdef") is None


def test_sweep_removes_only_old_day_folders_with_their_blobs(tmp_path):
    import time

    store = TraceStore(persist_dir=str(tmp_path), retention_days=7)
    now = time.time()

    def day(age):
        return time.strftime("%Y-%m-%d", time.gmtime(now - age * 86400))

    for age in (0, 3, 9, 30):
        blobs = tmp_path / day(age) / "tr.blobs"
        blobs.mkdir(parents=True)
        (blobs / "0123456789abcdef.txt").write_text("x")
        (tmp_path / day(age) / "tr.jsonl").write_text("{}\n")
    (tmp_path / "keep-me").mkdir()
    assert store.sweep(today=now) == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([day(0), day(3), "keep-me"])


async def test_export_restores_every_cut_value(tmp_path):
    store = TraceStore(persist_dir=str(tmp_path))
    tracer = Tracer(store)
    set_tracer(tracer)
    big = "z" * 9000
    with tracer.start_trace("run", trace_id="tr2"):
        with tracer.span("s", payload={"deep": [big]}):
            pass
    events = [store.restore_full("tr2", e.to_dict()) for e in store.get_trace("tr2")]
    texts = [e["attributes"].get("payload", {}).get("deep", [None])[0] for e in events if e["kind"] == "span.end"]
    assert texts == [big]
