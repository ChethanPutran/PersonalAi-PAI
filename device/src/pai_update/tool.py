"""``pai-update-tool``: the publisher's command line (used by the release workflows, runnable locally).

    pai-update-tool keygen                       print a NEW signing keypair (store the seed in a secret, never in git)
    pai-update-tool describe  ...                write a component.json for one built release
    pai-update-tool build     ...                aggregate descriptors -> signed stable/beta/dev manifests
    pai-update-tool verify    FILE --channel C   check a manifest exactly as a client would
    pai-update-tool show      FILE               print what a manifest offers (no verification)

The signing seed is read ONLY from the environment (``PAI_UPDATE_SIGNING_KEY``) and is never printed.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from .builder import apply_rollout, build_all, load_descriptors
from .crypto import Signer, TrustStore, generate_keypair, verify_manifest
from .errors import UpdateError
from .models import Artifact, ComponentRelease, Envelope
from .settings import UpdateSettings
from .versioning import Channel, release_channel

_ARTIFACT_SPEC_FIELDS = 5  # the PLATFORM:ARCH:FORMAT:FILE:URL part of --artifact


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _trust(args: argparse.Namespace) -> TrustStore:
    keys = {}
    for item in args.trusted_key or []:
        kid, _, pub = item.partition("=")
        keys[kid] = pub
    if not keys:
        built = UpdateSettings().trust_store()
        return built
    return TrustStore(keys)


def cmd_keygen(_: argparse.Namespace) -> int:
    seed, pub, kid = generate_keypair()
    print("Generated an Ed25519 update-signing key. Keep the seed secret; it is shown ONCE.\n", file=sys.stderr)
    print(f"PAI_UPDATE_SIGNING_KEY={seed}")
    print(
        f"\n# public (safe to commit; add to trusted_keys.json and Android kTrustedUpdateKeys)\n"
        f"key id: {kid}\npublic: {pub}",
        file=sys.stderr,
    )
    return 0


def cmd_describe(args: argparse.Namespace) -> int:
    artifacts: list[Artifact] = []
    for spec in args.artifact or []:
        # PLATFORM:ARCH:FORMAT:FILE:URL[:VERSION_CODE]; file is hashed here, url is where it will be served
        parts = spec.split(":", 4)
        if len(parts) != _ARTIFACT_SPEC_FIELDS:
            raise SystemExit(f"bad --artifact {spec!r}; use PLATFORM:ARCH:FORMAT:FILE:URL")
        platform, arch, fmt, file, rest = parts
        url, _, vcode = rest.partition("#vc=")
        path = Path(file)
        artifacts.append(
            Artifact(
                platform=platform,
                arch=arch,
                format=fmt,
                url=url,
                sha256=_sha256(path),
                size=path.stat().st_size,
                version_code=int(vcode) if vcode else None,
            )
        )
    for spec in args.oci or []:
        platform, _, rest = spec.partition(":")  # docker:IMAGE@sha256:DIGEST
        image, _, digest = rest.partition("@")
        artifacts.append(Artifact(platform=platform, format="oci", image=image, digest=digest))
    requires = dict(item.split("=", 1) for item in args.requires or [])
    changelog = {"summary": args.summary or ""}
    rel = ComponentRelease(
        id=args.id,
        version=args.version,
        channel=release_channel(args.version),
        released_at=datetime.now(UTC),
        min_updater=args.min_updater,
        requires=requires,
        restart=args.restart,
        changelog=changelog,
        artifacts=artifacts,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rel.model_dump(mode="json"), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {out}: {rel.id} {rel.version} ({rel.channel.value}), {len(artifacts)} artifact(s)")
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    signers = [Signer.from_env()]
    trust = _trust(args)
    releases = load_descriptors(
        Path(args.descriptors), repository=args.repository, require_tag_dirs=args.require_tag_dirs
    )
    if args.rollout:
        apply_rollout(releases, json.loads(Path(args.rollout).read_text(encoding="utf-8")))
    previous = {}
    if args.previous:
        for ch in Channel:
            p = Path(args.previous) / f"{ch.value}.json"
            if p.is_file():
                # the previous file came from a mutable release: only its SIGNED sequence may be trusted
                try:
                    payload = json.loads(trust.verify(Envelope.model_validate_json(p.read_bytes())))
                    previous[ch.value] = int(payload.get("sequence", 0))
                except Exception as exc:  # noqa: BLE001 - unsigned / forged: ignore it, sequence falls back to the clock
                    print(f"warning: ignoring previous {ch.value}.json ({exc})", file=sys.stderr)
    written = build_all(
        releases,
        signers,
        trust,
        repository=args.repository,
        out_dir=Path(args.out),
        previous=previous,
        validity_days=args.validity_days,
    )
    for ch, path in written.items():
        print(f"{ch}: {path} ({path.stat().st_size} bytes)")
    print(f"{len(releases)} release descriptor(s) processed")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    manifest = verify_manifest(Path(args.file).read_bytes(), _trust(args), expected_channel=Channel(args.channel))
    print(
        f"OK: {manifest.channel.value} sequence {manifest.sequence}, {len(manifest.components)} release(s), "
        f"expires {manifest.expires_at.isoformat()}"
    )
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    env = Envelope.model_validate_json(Path(args.file).read_bytes())
    data = json.loads(base64.b64decode(env.payload))
    print(f"UNVERIFIED view; signed by key ids: {[s.keyid for s in env.signatures]}")
    print(f"channel={data.get('channel')} sequence={data.get('sequence')} expires={data.get('expires_at')}")
    for c in data.get("components", []):
        print(
            f"  {c['id']:<22} {c['version']:<16} {', '.join(a['platform'] + '/' + a.get('arch', 'any') for a in c.get('artifacts', []))}"
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="pai-update-tool")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("keygen").set_defaults(fn=cmd_keygen)

    d = sub.add_parser("describe")
    d.add_argument("--id", required=True)
    d.add_argument("--version", required=True)
    d.add_argument("--out", required=True)
    d.add_argument("--artifact", action="append", help="PLATFORM:ARCH:FORMAT:FILE:URL[#vc=N]")
    d.add_argument("--oci", action="append", help="docker:IMAGE@sha256:DIGEST")
    d.add_argument("--requires", action="append", help="COMPONENT=SPECIFIER, e.g. backend=>=1.2")
    d.add_argument("--summary", default="")
    d.add_argument("--min-updater", type=int, default=1)
    d.add_argument("--restart", choices=["required", "none"], default="required")
    d.set_defaults(fn=cmd_describe)

    b = sub.add_parser("build")
    b.add_argument("--descriptors", required=True, help="directory searched for component.json files")
    b.add_argument("--out", required=True)
    b.add_argument("--repository", default="")
    b.add_argument("--previous", help="directory holding the currently published <channel>.json (for sequence)")
    b.add_argument("--rollout", help="JSON {component: {version: percent}}")
    b.add_argument(
        "--require-tag-dirs",
        action="store_true",
        help="descriptor folders must be named after their release tag and match it (CI signer)",
    )
    b.add_argument("--validity-days", type=int, default=30)
    b.add_argument("--trusted-key", action="append", help="KEYID=PUBLIC_B64 (default: built-in trusted_keys.json)")
    b.set_defaults(fn=cmd_build)

    v = sub.add_parser("verify")
    v.add_argument("file")
    v.add_argument("--channel", required=True, choices=[c.value for c in Channel])
    v.add_argument("--trusted-key", action="append")
    v.set_defaults(fn=cmd_verify)

    s = sub.add_parser("show")
    s.add_argument("file")
    s.set_defaults(fn=cmd_show)

    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except (UpdateError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
