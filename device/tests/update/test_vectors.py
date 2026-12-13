"""The committed cross-language vectors must match the Python implementation (and verify with it)."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from pai_update import crypto, errors
from pai_update.versioning import Channel

from . import gen_vectors

COMMITTED = Path(gen_vectors.OUT)


def test_committed_vectors_are_current():
    assert COMMITTED.exists(), "run: python device/tests/update/gen_vectors.py"
    assert json.loads(COMMITTED.read_text()) == json.loads(json.dumps(gen_vectors.build(), sort_keys=True)), (
        "vectors are stale: run python device/tests/update/gen_vectors.py and commit the result"
    )


@pytest.mark.parametrize("case", gen_vectors.build()["cases"], ids=lambda c: c["name"])
def test_python_agrees_with_every_vector(case):
    trust = crypto.TrustStore(gen_vectors.build()["public_keys"])
    now = datetime.fromisoformat(case["now"].replace("Z", "+00:00"))
    raw = json.dumps(case["envelope"]).encode()
    exp = case["expect"]
    if exp.get("ok"):
        m = crypto.verify_manifest(
            raw, trust, expected_channel=Channel(case["channel"]), now=now, last_sequence=case["last_sequence"]
        )
        assert m.sequence == exp["sequence"]
        assert [{"id": c.id, "version": c.version, "channel": c.channel.value} for c in m.components] == exp[
            "components"
        ]
    else:
        with pytest.raises(errors.UpdateError) as e:
            crypto.verify_manifest(
                raw, trust, expected_channel=Channel(case["channel"]), now=now, last_sequence=case["last_sequence"]
            )
        assert e.value.code == exp["error"]
