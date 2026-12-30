"""Parameter binding for consent grants, and the canonical-parameters hashing shared with the
scheduler's per-schedule consent (one definition of "same parameters").

A grant is always bound to (user, plugin, capability, device). On top of that the user picks
how tightly it is bound to the call's PARAMETERS:

  any    the capability on that device, whatever the parameters;
  exact  the sha256 of ALL parameters (canonical JSON) — change anything and it asks again;
  keys   the sha256 of only the listed parameters — the others may vary freely.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

if TYPE_CHECKING:
    from pai.security.consent.models import ParamPreview

_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]{0,63}$")
MAX_BOUND_KEYS = 20
# Pinning the first also pins the others when the call has them: `rm -rf build` approved in one folder is not
# approved in another. A call without them keeps the hash it always had.
_PINNED_WITH: dict[str, tuple[str, ...]] = {"command": ("cwd",)}


def canonical_parameters(parameters: Mapping[str, Any] | None) -> str:
    """Stable JSON: same parameters => same text, regardless of key order or spacing."""
    return json.dumps(parameters or {}, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


class BindingMode(StrEnum):
    ANY = "any"
    EXACT = "exact"
    KEYS = "keys"


class ParamBinding(BaseModel):
    model_config = ConfigDict(frozen=True)

    mode: BindingMode = BindingMode.EXACT
    keys: list[str] = Field(default_factory=list)

    @field_validator("keys")
    @classmethod
    def _plain_keys(cls, keys: list[str]) -> list[str]:
        bad = [k for k in keys if not isinstance(k, str) or not _KEY_RE.match(k)]
        if bad:
            raise ValueError(f"invalid parameter name(s): {bad[:3]}")
        if len(keys) > MAX_BOUND_KEYS:
            raise ValueError(f"at most {MAX_BOUND_KEYS} parameters can be bound")
        return sorted(set(keys))

    @model_validator(mode="after")
    def _keys_match_mode(self) -> ParamBinding:
        if self.mode == BindingMode.KEYS and not self.keys:
            raise ValueError("binding mode 'keys' needs at least one parameter name")
        if self.mode != BindingMode.KEYS and self.keys:
            raise ValueError(f"binding mode '{self.mode.value}' takes no parameter names")
        return self

    def hash_of(self, parameters: Mapping[str, Any] | None) -> str:
        """The value a grant stores / a later call is compared against ('' for ``any``)."""
        params = dict(parameters or {})
        if self.mode == BindingMode.ANY:
            return ""
        if self.mode == BindingMode.EXACT:
            subject = params
        else:
            also = {c for k in self.keys for c in _PINNED_WITH.get(k, ()) if params.get(c)}
            subject = {k: params.get(k) for k in {*self.keys, *also}}
        return hashlib.sha256(canonical_parameters(subject).encode("utf-8")).hexdigest()

    def unknown_keys(self, parameters: Mapping[str, Any] | None) -> list[str]:
        """Bound names that the call does not even have (a grant on them would be meaningless)."""
        have = set(parameters or {})
        return [k for k in self.keys if k not in have]

    def matches(self, stored_hash: str, parameters: Mapping[str, Any] | None) -> bool:
        return self.mode == BindingMode.ANY or self.hash_of(parameters) == stored_hash


DEFAULT_BINDING = ParamBinding(mode=BindingMode.EXACT)

# Capabilities whose remembered approval must name these parameters: approving `ls` for a session
# must never approve `rm`. Enforced where grants are created AND where they are matched.
BOUND_PARAMETERS: dict[str, tuple[str, ...]] = {
    "shell.exec": ("command",),
    # Approving "send report.pdf to my phone" for a session must never approve "send ~/.bashrc to any device".
    "transfer.send": ("path", "to_device"),
    "transfer.stage": ("path", "from_device"),
    # Stopping one process or container must never approve stopping another.
    "process.kill": ("pid",),
    "docker.start": ("container",),
    "docker.stop": ("container",),
    "docker.restart": ("container",),
}


def required_keys(capability: str | None) -> tuple[str, ...]:
    return BOUND_PARAMETERS.get(capability or "", ())


def binding_allowed(capability: str | None, binding: ParamBinding) -> bool:
    """False when ``binding`` would let a bound capability vary the parameters it must pin."""
    need = required_keys(capability)
    if not need:
        return True
    if binding.mode == BindingMode.EXACT:
        return True  # pins everything, including the command
    return binding.mode == BindingMode.KEYS and set(need) <= set(binding.keys)


# Capabilities whose every call has different parameters by nature (a click on another element, text typed
# into another field). An EXACT grant for one call can never cover the next, so "allow for this session" would
# keep asking. Their suggested binding is "any parameters"; the user can still narrow it, and the scope/risk
# limits (session only, never always, camera/shell excluded) are unchanged.
_ANY_BY_DEFAULT_PREFIXES = ("computer.",)


def default_binding_for(capability: str | None) -> ParamBinding:
    need = required_keys(capability)
    if need:
        return ParamBinding(mode=BindingMode.KEYS, keys=list(need))
    if (capability or "").startswith(_ANY_BY_DEFAULT_PREFIXES):
        return ParamBinding(mode=BindingMode.ANY)
    return DEFAULT_BINDING


_SENSITIVE = re.compile(
    r"(token|password|passwd|secret|api[_-]?key|authorization|credential|cookie|private[_-]?key)", re.I
)
PREVIEW_MAX = 120
# A value the approval PINS (a shell command, a file path) is what the person actually approves, so it is shown whole
# up to a generous bound instead of being cut at PREVIEW_MAX (ISS-0124).
PINNED_PREVIEW_MAX = 4000
# What a connected service gets may reach other people: the person approving it sees all of it.
WHOLE_PREVIEW_MAX = 20_000


def preview_parameters(
    parameters: Mapping[str, Any] | None,
    only: list[str] | None = None,
    capability: str | None = None,
    *,
    whole: bool = False,
) -> list[ParamPreview]:
    """(name, value_preview) pairs for the approval dialog. Secret-looking values are masked,
    long values truncated, except the parameters ``capability`` must pin (``BOUND_PARAMETERS``), shown in full up to
    ``PINNED_PREVIEW_MAX``. ``whole``: every value in full up to ``WHOLE_PREVIEW_MAX``, and a cut says how much is
    missing. Returns ParamPreview models (imported lazily to avoid a cycle)."""
    from pai.security.consent.models import ParamPreview

    out = []
    pinned = set(required_keys(capability))
    for name in sorted(parameters or {}):
        if only is not None and name not in only:
            continue
        value = (parameters or {})[name]
        if _SENSITIVE.search(name):
            text = "••••••"
        else:
            text = value if isinstance(value, str) else json.dumps(value, default=str, ensure_ascii=False)
            if whole:
                missing = len(text) - WHOLE_PREVIEW_MAX
                text = f"{text[:WHOLE_PREVIEW_MAX]}… ({missing} more characters are not shown)" if missing > 0 else text
            else:
                limit = PINNED_PREVIEW_MAX if name in pinned else PREVIEW_MAX
                text = text if len(text) <= limit else text[: limit - 1] + "…"
        out.append(ParamPreview(name=name, value_preview=text))
    return out
