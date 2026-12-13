"""Small helpers shared by the memory stores: JSON fallback, metadata filters, keyword tokens, LIKE escaping."""

import dataclasses
import re
from datetime import datetime
from typing import Any


def _json_default(obj: Any) -> Any:
    """Fallback for json.dumps on non-primitive types."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "__dict__"):
        return {k: v for k, v in obj.__dict__.items() if not k.startswith("_")}
    return str(obj)


def _matches_where(
    metadata: dict[str, Any],
    where: dict[str, Any],
) -> bool:
    """
    Minimal Chroma-style where-clause evaluator for the in-memory
    fallback path.

    Supports the operators the codebase actually uses:
      - plain equality:  {"user_id": "alice"}
      - $eq / $ne / $in / $nin:  {"user_id": {"$eq": "alice"}}
      - nested field access is not supported; metadata is flat

    Chroma's full grammar (compound $and/$or, numeric comparisons) is
    not implemented here. If the fallback is ever used in production,
    extend this to match. For local dev — the only place the fallback
    runs — the subset above is sufficient.
    """
    for key, cond in where.items():
        if key == "$and":  # compound clauses (document index filters)
            if not all(_matches_where(metadata, c) for c in cond):
                return False
            continue
        if key == "$or":
            if not any(_matches_where(metadata, c) for c in cond):
                return False
            continue
        value = metadata.get(key)
        if isinstance(cond, dict):
            if "$eq" in cond and value != cond["$eq"]:
                return False
            if "$ne" in cond and value == cond["$ne"]:
                return False
            if "$in" in cond and value not in cond["$in"]:
                return False
            if "$nin" in cond and value in cond["$nin"]:
                return False
        else:
            if value != cond:
                return False
    return True


_TOKEN_RE = re.compile(r"[\w']{3,}", re.UNICODE)


def keyword_tokens(query: str, *, max_tokens: int = 8) -> list[str]:
    """Distinct lowercase words (>=3 chars) from a free-text query, in order."""
    seen: list[str] = []
    for tok in _TOKEN_RE.findall((query or "").lower()):
        if tok not in seen:
            seen.append(tok)
        if len(seen) >= max_tokens:
            break
    return seen


def like_pattern(token: str) -> str:
    """LIKE pattern for ``token`` with wildcard characters escaped (use ESCAPE '\\')."""
    escaped = token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"
