"""Data types of a code review run: what to review (``ReviewConfig``), what was found (``Finding``), where a run stands."""
from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = 1
CATEGORIES = ("bug", "security", "robustness", "performance", "improvement", "test-gap")
SEVERITIES = ("high", "medium", "low")
VERDICTS = ("yes", "no", "unsure")

DEFAULT_INCLUDE = ("**/*.py",)
DEFAULT_EXCLUDE = (
    "**/__pycache__/**", "**/.git/**", "**/.venv/**", "**/venv/**", "**/node_modules/**", "**/build/**", "**/dist/**",
    "**/.dart_tool/**", "**/vendor/**", "**/migrations/**", "**/*.min.js", "**/*_pb2.py", "**/*_pb2_grpc.py",
    "**/.env*", "**/*secret*", "**/*credential*", "**/*.pem", "**/*.key", "**/id_rsa*",
)


class ReviewError(ValueError):
    """A run that cannot start (bad root, nothing to review, a run is already going). The message is for the user."""


@dataclass(frozen=True)
class ReviewConfig:
    """Everything that decides WHAT is reviewed and HOW HARD. Plain data: it is stored with the run and shown to the user."""
    root: str                                         # repository folder; every path is relative to it and stays inside it
    paths: Tuple[str, ...] = ()                       # sub-folders / files to look at ("" = the whole root)
    include: Tuple[str, ...] = DEFAULT_INCLUDE
    exclude: Tuple[str, ...] = DEFAULT_EXCLUDE
    rules: str = ""                                   # the project's own rules, one per line (shown to the reviewer as data)
    verify: str = "direct"                            # direct | admin | none
    categories: Tuple[str, ...] = CATEGORIES
    max_files: int = 1500
    max_file_bytes: int = 300_000
    chunk_chars: int = 24_000                         # code per model call (about 7k tokens)
    max_findings_per_chunk: int = 8
    workers: int = 3
    max_hours: float = 0.0                            # 0 = no deadline
    max_consecutive_failures: int = 8                 # the model is down: stop instead of failing every chunk
    min_severity: str = "low"
    only_changed_since: Optional[str] = None          # reserved: a git ref (not used by the engine itself)

    def to_json(self) -> Dict[str, Any]:
        d = asdict(self)
        return {k: (list(v) if isinstance(v, tuple) else v) for k, v in d.items()}

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> "ReviewConfig":
        known = {f for f in cls.__dataclass_fields__}
        clean = {k: (tuple(v) if isinstance(v, list) else v) for k, v in (data or {}).items() if k in known}
        return cls(**clean)


@dataclass
class Chunk:
    """A piece of one file sent to the model in one call. Line numbers are the real ones in the file."""
    path: str
    start: int
    end: int
    text: str                                         # the code of lines start..end
    context: str = ""                                 # imports above it (marked as context, not reviewed)
    symbols: Tuple[str, ...] = ()

    @property
    def id(self) -> str:
        """Stable while the code is unchanged: a re-run skips it, an edited chunk is reviewed again."""
        return f"{self.path}:{self.start}-{self.end}:{hashlib.sha1(self.text.encode('utf-8', 'replace')).hexdigest()[:10]}"


@dataclass
class Finding:
    id: str
    path: str
    line: int
    severity: str
    category: str
    claim: str
    quote: str
    why: str = ""
    suggestion: str = ""
    chunk_id: str = ""
    source: str = "review"                            # review | cross
    verdict: str = "pending"                          # pending | yes | no | unsure | skipped
    verdict_reason: str = ""
    failing_input: str = ""

    def to_json(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> "Finding":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


def finding_id(path: str, line: int, claim: str) -> str:
    norm = re.sub(r"\W+", " ", claim.lower()).strip()[:120]
    return hashlib.sha1(f"{path}|{line // 5}|{norm}".encode()).hexdigest()[:12]


@dataclass
class Progress:
    """Counters the UI polls. Cheap to build, safe to show."""
    state: str = "idle"                               # idle | running | stopping | done | stopped | failed
    files_total: int = 0
    chunks_total: int = 0
    chunks_done: int = 0
    chunks_failed: int = 0
    chunks_skipped: int = 0                           # already reviewed in an earlier run (resume)
    findings: int = 0
    dropped_unquoted: int = 0                         # the quote was not in the file: invented
    verified: int = 0
    verify_total: int = 0
    current: str = ""
    error: str = ""
    started_at: float = 0.0
    updated_at: float = 0.0
    eta_s: Optional[float] = None
    llm_calls: int = 0

    def to_json(self) -> Dict[str, Any]:
        return asdict(self)


def clamp_choice(value: Any, allowed: Tuple[str, ...], default: str) -> str:
    v = str(value or "").strip().lower()
    return v if v in allowed else default


def severity_rank(sev: str) -> int:
    return {"high": 0, "medium": 1, "low": 2}.get(sev, 3)


def parse_config(data: Dict[str, Any], *, default_root: str) -> ReviewConfig:
    """Build a validated config from user input (the admin form / CLI): every field bounded, unknown keys ignored."""
    def ints(key: str, default: int, lo: int, hi: int) -> int:
        try:
            return max(lo, min(hi, int(data.get(key, default))))
        except (TypeError, ValueError):
            return default

    def strs(key: str, default: Tuple[str, ...], limit: int = 40) -> Tuple[str, ...]:
        raw = data.get(key)
        if raw is None or raw == "" or raw == []:
            return default
        items = raw.split(",") if isinstance(raw, str) else list(raw)
        return tuple(dict.fromkeys(str(x).strip()[:200] for x in items if str(x).strip()))[:limit] or default

    try:
        hours = max(0.0, min(72.0, float(data.get("max_hours") or 0)))
    except (TypeError, ValueError):
        hours = 0.0
    return ReviewConfig(
        root=str(data.get("root") or default_root),
        paths=strs("paths", ()),
        include=strs("include", DEFAULT_INCLUDE),
        exclude=tuple(dict.fromkeys((*DEFAULT_EXCLUDE, *strs("exclude", ())))),
        rules=str(data.get("rules") or "")[:4000],
        verify=clamp_choice(data.get("verify"), ("direct", "admin", "none"), "direct"),
        categories=tuple(c for c in strs("categories", CATEGORIES) if c in CATEGORIES) or CATEGORIES,
        max_files=ints("max_files", 1500, 1, 20000),
        workers=ints("workers", 3, 1, 8),
        chunk_chars=ints("chunk_chars", 24000, 4000, 60000),
        max_hours=hours,
        min_severity=clamp_choice(data.get("min_severity"), SEVERITIES, "low"),
    )
