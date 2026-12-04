import hashlib
import threading
from datetime import timedelta

import httpx
import pytest

from pai_update.errors import DownloadError, ManifestError
from pai_update.models import Artifact, Rollout
from pai_update.policy import rollout_bucket, select_updates
from pai_update.settings import ComponentPolicy, InstallWindow, UpdateSettings
from pai_update.source import HttpSource
from pai_update.state import StateStore, utcnow
from pai_update.versioning import Channel

from .helpers import NOW, manifest, release


def sel(releases, *, installed=None, settings=None, channel=Channel.STABLE, **kw):
    m = manifest(channel, releases)
    return select_updates({channel: m}, settings=settings or UpdateSettings(channel=channel), platform="linux",
                          arch="x86_64", installed=installed or {"app": "1.0.0"}, device_id="dev-1", **kw)


# ---------------------------------------------------------------- policy
def test_newest_compatible_release_is_chosen():
    cands, _ = sel([release("app", "1.1.0", b"a"), release("app", "1.2.0", b"b"), release("app", "0.9.0", b"c")])
    assert [c.version for c in cands] == ["1.2.0"]


def test_nothing_newer_means_no_candidate():
    cands, rej = sel([release("app", "1.0.0", b"a"), release("app", "0.9.0", b"c")])
    assert cands == [] and rej == []


def test_the_stable_channel_never_sees_prereleases_even_if_a_manifest_lists_them():
    cands, rej = sel([release("app", "1.3.0-beta.1", b"a"), release("app", "1.1.0", b"b")])
    assert [c.version for c in cands] == ["1.1.0"]
    assert rej[0].code == "channel"


def test_beta_and_dev_channels_see_more():
    rels = [release("app", "1.3.0-dev.4", b"d"), release("app", "1.2.0-beta.1", b"b"), release("app", "1.1.0", b"s")]
    assert sel(rels, channel=Channel.BETA)[0][0].version == "1.2.0-beta.1"
    assert sel(rels, channel=Channel.DEV)[0][0].version == "1.3.0-dev.4"


def test_each_component_can_follow_its_own_channel():
    settings = UpdateSettings(channel=Channel.STABLE,
                              components={"plugin:browser": ComponentPolicy(channel=Channel.BETA)})
    stable = manifest(Channel.STABLE, [release("app", "1.1.0", b"a")])
    beta = manifest(Channel.BETA, [release("plugin:browser", "2.0.0-beta.1", b"p"), release("app", "1.2.0-beta.1", b"b")])
    cands, _ = select_updates({Channel.STABLE: stable, Channel.BETA: beta}, settings=settings, platform="linux",
                              arch="any", installed={"app": "1.0.0", "plugin:browser": "1.0.0"})
    assert {c.component_id: c.version for c in cands} == {"app": "1.1.0", "plugin:browser": "2.0.0-beta.1"}


def test_pin_max_version_disabled_and_external():
    rels = [release("app", "1.1.0", b"a"), release("app", "1.2.0", b"b"), release("app", "1.3.0", b"c")]
    pinned = UpdateSettings(components={"app": ComponentPolicy(pin="1.2.0")})
    assert sel(rels, settings=pinned)[0][0].version == "1.2.0"
    capped = UpdateSettings(components={"app": ComponentPolicy(max_version="1.2.0")})
    assert sel(rels, settings=capped)[0][0].version == "1.2.0"
    off = UpdateSettings(components={"app": ComponentPolicy(enabled=False)})
    assert sel(rels, settings=off)[0] == []
    ext = UpdateSettings(components={"app": ComponentPolicy(managed_by="external")})
    assert sel(rels, settings=ext)[0][0].installable is False


def test_requires_known_and_unknown_dependencies():
    rel = release("app", "1.1.0", b"a", requires={"backend": ">=1.2"})
    assert sel([rel], context_versions={"backend": "1.2.5"})[0][0].version == "1.1.0"
    cands, rej = sel([rel], context_versions={"backend": "1.1.0"})
    assert cands == [] and rej[0].code == "requires_unsatisfied"
    cands, rej = sel([rel])
    assert cands == [] and rej[0].code == "requires_unknown"          # unknown never counts as satisfied


def test_an_older_compatible_release_is_used_when_the_newest_is_blocked():
    new = release("app", "1.2.0", b"b", requires={"backend": ">=2"})
    old = release("app", "1.1.0", b"a", requires={"backend": ">=1"})
    cands, rej = sel([new, old], context_versions={"backend": "1.5"})
    assert [c.version for c in cands] == ["1.1.0"] and rej[0].version == "1.2.0"


def test_known_bad_versions_and_missing_artifacts_and_updater_protocol():
    rels = [release("app", "1.2.0", b"b"), release("app", "1.1.0", b"a")]
    cands, rej = sel(rels, bad=lambda c, v: v == "1.2.0")
    assert cands[0].version == "1.1.0" and rej[0].code == "known_bad"
    mac = release("app", "1.1.0", b"a", artifact=Artifact(platform="macos", format="tar.gz", url="https://x/a",
                                                          sha256="a" * 64, size=1))
    assert sel([mac])[1][0].code == "no_artifact"
    assert sel([release("app", "1.1.0", b"a", min_updater=2)])[1][0].code == "updater_too_old"


def test_staged_rollout_is_deterministic_and_roughly_proportional():
    assert rollout_bucket("d1", "app", "1.1.0") == rollout_bucket("d1", "app", "1.1.0")
    got = sum(rollout_bucket(f"device-{i}", "app", "1.1.0") < 30 for i in range(2000))
    assert 450 < got < 750                                              # ~30% of 2000
    rel = release("app", "1.1.0", b"a", rollout=Rollout(percent=0))
    assert sel([rel])[1][0].code == "rollout"
    rel100 = release("app", "1.1.0", b"a", rollout=Rollout(percent=100))
    assert sel([rel100])[0][0].version == "1.1.0"


def test_install_window_wraps_midnight():
    from datetime import datetime
    at = lambda h: datetime(2026, 1, 1, h, 30).astimezone()          # naive = local time
    night = InstallWindow(start_hour=22, end_hour=6)
    assert night.allows(at(23)) and night.allows(at(3)) and not night.allows(at(12))
    day = InstallWindow(start_hour=2, end_hour=5)
    assert day.allows(at(3)) and not day.allows(at(5)) and not day.allows(at(1))
    assert InstallWindow(start_hour=7, end_hour=7).allows(at(15))     # equal = always


# ---------------------------------------------------------------- state
def test_state_round_trip_and_transaction_rollback_on_error(tmp_path):
    store = StateStore(tmp_path / "s" / "state.json")
    with store.transaction() as s:
        s.component("app").installed = "1.0.0"
    assert store.read().components["app"].installed == "1.0.0"
    with pytest.raises(RuntimeError):
        with store.transaction() as s:
            s.component("app").installed = "9.9.9"
            raise RuntimeError("boom")
    assert store.read().components["app"].installed == "1.0.0"          # nothing was written


def test_install_id_is_stable_and_corrupt_state_is_quarantined(tmp_path):
    store = StateStore(tmp_path / "state.json")
    with store.transaction() as s:
        first = s.install_id
    assert store.read().install_id == first
    (tmp_path / "state.json").write_text("{not json")
    fresh = store.read()
    assert fresh.components == {} and list(tmp_path.glob("state.json.corrupt-*"))


def test_concurrent_transactions_do_not_lose_updates(tmp_path):
    store = StateStore(tmp_path / "state.json")

    def work():
        for _ in range(25):
            with store.transaction() as s:
                s.sequences["n"] = s.sequences.get("n", 0) + 1

    threads = [threading.Thread(target=work) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert store.read().sequences["n"] == 200


def test_history_is_capped(tmp_path):
    store = StateStore(tmp_path / "state.json")
    with store.transaction() as s:
        for i in range(120):
            s.component("app").log("e", str(i))
    assert len(store.read().components["app"].history) == 50


# ---------------------------------------------------------------- source
def src(handler, **kw):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)

    async def nosleep(_):
        return None

    return HttpSource("https://github.com/o/r/releases/download/update-manifests", client=client, sleep=nosleep, **kw)


def art(blob: bytes, url="https://github.com/o/r/releases/download/x/a.bin") -> Artifact:
    return Artifact(platform="any", format="tar.gz", url=url, sha256=hashlib.sha256(blob).hexdigest(), size=len(blob))


async def test_manifest_fetch_etag_and_missing():
    calls = []

    def handler(req: httpx.Request):
        calls.append(req)
        if req.url.path.endswith("stable.json"):
            if req.headers.get("if-none-match") == '"v1"':
                return httpx.Response(304)
            return httpx.Response(200, content=b"{}", headers={"etag": '"v1"'})
        return httpx.Response(404)

    s = src(handler)
    got = await s.fetch_manifest(Channel.STABLE)
    assert got.raw == b"{}" and got.etag == '"v1"'
    assert await s.fetch_manifest(Channel.STABLE, '"v1"') is None
    with pytest.raises(ManifestError, match="no beta manifest"):
        await s.fetch_manifest(Channel.BETA)


async def test_only_https_and_allowed_hosts():
    s = src(lambda r: httpx.Response(200, content=b"x"))
    for url in ("http://github.com/a", "https://evil.example/a", "file:///etc/passwd"):
        bad = Artifact.model_construct(platform="any", arch="any", format="tar.gz", url=url, sha256="a" * 64, size=1)
        with pytest.raises(DownloadError):
            await s.download(bad, None)                                 # type: ignore[arg-type]


async def test_redirects_are_followed_but_each_hop_is_checked(tmp_path):
    blob = b"payload"

    def handler(req: httpx.Request):
        if req.url.host == "github.com":
            return httpx.Response(302, headers={"location": "https://objects.githubusercontent.com/blob"})
        return httpx.Response(200, content=blob)

    out = await src(handler).download(art(blob), tmp_path / "a.bin")
    assert out.read_bytes() == blob

    def evil(req: httpx.Request):
        return httpx.Response(302, headers={"location": "https://evil.example/blob"})

    with pytest.raises(DownloadError, match="not in the allowed"):
        await src(evil).download(art(blob), tmp_path / "b.bin")


async def test_download_resumes_with_a_range_request(tmp_path):
    blob = bytes(range(256)) * 100
    seen = {}

    def handler(req: httpx.Request):
        seen["range"] = req.headers.get("range")
        start = int(req.headers["range"].split("=")[1].rstrip("-")) if req.headers.get("range") else 0
        return httpx.Response(206 if start else 200, content=blob[start:])

    dest = tmp_path / "a.bin"
    (tmp_path / "a.bin.part").write_bytes(blob[:5000])
    await src(handler).download(art(blob), dest)
    assert seen["range"] == "bytes=5000-" and dest.read_bytes() == blob


async def test_a_server_that_ignores_range_restarts_from_scratch(tmp_path):
    blob = b"0123456789" * 50
    (tmp_path / "a.bin.part").write_bytes(b"garbage")
    await src(lambda r: httpx.Response(200, content=blob)).download(art(blob), tmp_path / "a.bin")
    assert (tmp_path / "a.bin").read_bytes() == blob


async def test_oversize_download_is_cut_off_at_the_signed_size(tmp_path):
    blob = b"x" * 100
    s = src(lambda r: httpx.Response(200, content=b"x" * 5000))
    with pytest.raises(DownloadError, match="larger than the signed size"):
        await s.download(art(blob), tmp_path / "a.bin")
    assert not (tmp_path / "a.bin").exists()


async def test_short_download_is_not_accepted(tmp_path):
    with pytest.raises(DownloadError, match="incomplete"):
        await src(lambda r: httpx.Response(200, content=b"x" * 10)).download(art(b"x" * 100), tmp_path / "a.bin")


async def test_transient_errors_are_retried_then_give_up(tmp_path):
    blob = b"ok-data"
    n = {"c": 0}

    def flaky(req: httpx.Request):
        n["c"] += 1
        return httpx.Response(503, headers={"retry-after": "1"}) if n["c"] < 3 else httpx.Response(200, content=blob)

    await src(flaky).download(art(blob), tmp_path / "a.bin")
    assert n["c"] == 3
    with pytest.raises(DownloadError, match="after 4 attempts"):
        await src(lambda r: httpx.Response(500)).download(art(blob), tmp_path / "b.bin")
    with pytest.raises(DownloadError, match="HTTP 403"):                  # not retried
        await src(lambda r: httpx.Response(403)).download(art(blob), tmp_path / "c.bin")


async def test_rate_limit_slows_the_download(tmp_path):
    slept = []

    async def fake_sleep(d):
        slept.append(d)

    blob = b"x" * 200_000
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=blob)))
    s = HttpSource("https://github.com/x", client=client, rate_limit_kbps=100, sleep=fake_sleep)
    await s.download(art(blob), tmp_path / "a.bin")
    assert slept and max(slept) > 0.1
