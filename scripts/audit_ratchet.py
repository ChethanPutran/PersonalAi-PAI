#!/usr/bin/env python3
"""Ratchet for known-vulnerable dependencies: advisories already recorded are tolerated, a new one fails.

``pip-audit -f json`` lists every advisory that hits a locked package. The lock predates this check, so failing on all of
them would block every build; instead ``scripts/lint_baseline/pip_audit.json`` records ``package -> advisory ids``. A run
fails when an advisory is NOT in the baseline (a new package vulnerability, or a package that was not vulnerable).
Fixing is never blocked; ``--update`` rewrites the baseline with the current advisories and refuses to add one unless
``--allow-growth`` is given, so the baseline cannot launder a new vulnerability.

    uv export --frozen --no-hashes --no-emit-project -o requirements.txt
    pip-audit -r requirements.txt --no-deps --disable-pip -f json -o audit.json
    scripts/audit_ratchet.py audit.json [--update [--allow-growth]]

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASELINE = Path(__file__).resolve().parent / "lint_baseline" / "pip_audit.json"

EXIT_OK = 0
EXIT_VIOLATIONS = 1

Advisories = dict[str, list[str]]


def advisories_from_report(report: dict[str, object]) -> Advisories:
    """Return ``package -> sorted unique advisory ids`` from a pip-audit JSON report (packages without any are left out)."""
    found: Advisories = {}
    dependencies = report.get("dependencies", [])
    if not isinstance(dependencies, list):
        raise ValueError("pip-audit report has no 'dependencies' list")
    for dep in dependencies:
        ids = sorted({str(v["id"]) for v in dep.get("vulns", [])})
        if ids:
            found[str(dep["name"]).lower()] = ids
    return found


def new_advisories(current: Advisories, baseline: Advisories) -> Advisories:
    """Advisories in ``current`` that the baseline does not allow."""
    fresh: Advisories = {}
    for package, ids in current.items():
        extra = sorted(set(ids) - set(baseline.get(package, [])))
        if extra:
            fresh[package] = extra
    return fresh


def main(argv: list[str] | None = None) -> int:
    """Compare a pip-audit JSON report with the baseline; return the process exit status."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", type=Path, help="pip-audit JSON report")
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--update", action="store_true", help="write the current advisories as the new baseline")
    parser.add_argument("--allow-growth", action="store_true", help="with --update: accept NEW advisories")
    args = parser.parse_args(argv)

    current = advisories_from_report(json.loads(args.report.read_text(encoding="utf-8")))
    baseline: Advisories = json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline.exists() else {}
    fresh = new_advisories(current, baseline)

    if args.update:
        if fresh and not args.allow_growth:
            print(f"Refusing to record {sum(map(len, fresh.values()))} new advisories (use --allow-growth).")
            return EXIT_VIOLATIONS
        args.baseline.write_text(json.dumps(dict(sorted(current.items())), indent=2) + "\n", encoding="utf-8")
        print(f"Baseline written: {sum(map(len, current.values()))} advisories in {len(current)} packages.")
        return EXIT_OK

    if fresh:
        print(
            "New vulnerable dependencies (upgrade the package, or record it on purpose with --update --allow-growth):"
        )
        for package, ids in sorted(fresh.items()):
            print(f"  {package}: {', '.join(ids)}")
        return EXIT_VIOLATIONS
    fixed = sum(len(set(ids) - set(current.get(p, []))) for p, ids in baseline.items())
    print(
        f"No new advisories ({sum(map(len, current.values()))} tolerated; {fixed} in the baseline are fixed: run --update)."
    )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
