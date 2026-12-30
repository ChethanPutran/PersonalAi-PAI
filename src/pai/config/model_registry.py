"""The model registry: `config/models.yaml`, the one place that knows which models exist, what they can do and
what they cost.

    llm[]             name, provider, tool_use/reasoning/vision, context_length, max_output_length, prices per million
    speech.stt[]      per_minute_cost                (billed per second of audio)
    speech.tts[]      per_1k_chars_cost              (billed per input character)
    embeddings[], decision[]

(Older layouts still load: `llm.chat[]` and `models.embeddings[]`.)

Used for: LLM cost (token prices), voice cost (STT/TTS prices), startup checks that the configured models exist and
can do what their role needs (a planner/agent model must support tools), and the admin "Models & prices" table.
Prices in `llm_pricing` (config.yaml) still win: that is the per-deployment override.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, ValidationError

from pai.common.enums.llm import LLMProviderName, LLMRouteName, ReasoningEffort
from pai.config.models.llm import ModelPrice
from pai.llm.routes import ROUTES_NEEDING_TOOLS

_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMB]?)\s*$", re.I)
_MULT = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}


class ModelRegistryError(ValueError):
    """models.yaml is malformed (every problem is listed in the message)."""


def parse_size(value: Any) -> int | None:
    """`33K` -> 33000, `1.1M` -> 1100000, `4096` -> 4096, None -> None. Anything else is an error."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    m = _SIZE.match(str(value))
    if not m:
        raise ValueError(f"{value!r} is not a size (use 4096, 33K, 1.1M)")
    return round(float(m.group(1)) * _MULT[m.group(2).upper()])


def _flag(value: Any) -> bool | None:
    """`enabled`/`disabled` (or a bool) -> bool; absent -> None (unknown)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    v = str(value).strip().lower()
    if v in ("enabled", "true", "yes", "on"):
        return True
    if v in ("disabled", "false", "no", "off"):
        return False
    raise ValueError(f"{value!r} is not enabled/disabled")


class _Base(BaseModel):
    name: str = Field(min_length=1)
    provider: str | None = None


class LLMModelInfo(_Base):
    tool_use: bool | None = None
    reasoning: bool | None = None
    # reasoning_effort values the gateway accepts for this model ("none" = reasoning off). Empty = the model's
    # reasoning cannot be controlled, so `llm_reasoning` is never sent to it.
    reasoning_efforts: list[str] = Field(default_factory=list)
    vision: bool | None = None
    context_length: int | None = None
    max_output_length: int | None = None
    input_per_million: float | None = Field(default=None, ge=0)
    output_per_million: float | None = Field(default=None, ge=0)
    cache_read_per_million: float | None = Field(default=None, ge=0)
    cache_write_per_million: float | None = Field(default=None, ge=0)

    @property
    def price(self) -> ModelPrice | None:
        if self.input_per_million is None and self.output_per_million is None:
            return None
        return ModelPrice(
            input_per_million=self.input_per_million or 0.0, output_per_million=self.output_per_million or 0.0
        )


class SttModelInfo(_Base):
    per_minute_cost: float | None = Field(default=None, ge=0)


class TtsModelInfo(_Base):
    per_1k_chars_cost: float | None = Field(default=None, ge=0)


class ModelRegistry(BaseModel):
    llm: dict[str, LLMModelInfo] = Field(default_factory=dict)
    embeddings: dict[str, LLMModelInfo] = Field(default_factory=dict)
    decision: dict[str, LLMModelInfo] = Field(default_factory=dict)
    stt: dict[str, SttModelInfo] = Field(default_factory=dict)
    tts: dict[str, TtsModelInfo] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    source: str | None = None

    # ------------------------------------------------------------- prices
    def llm_pricing(self) -> dict[str, ModelPrice]:
        """USD per million tokens for every model that has a price (chat, embedding, decision)."""
        out: dict[str, ModelPrice] = {}
        for group in (self.embeddings, self.decision, self.llm):
            for name, m in group.items():
                if m.price is not None:
                    out[name] = m.price
        return out

    def stt_price(self, name: str | None) -> float | None:
        m = self.stt.get(name or "")
        return m.per_minute_cost if m else None

    def tts_price(self, name: str | None) -> float | None:
        m = self.tts.get(name or "")
        return m.per_1k_chars_cost if m else None

    def reasoning_support(self) -> dict[str, tuple[str, ...]]:
        """model -> the reasoning_effort values it accepts (only models that declare any)."""
        return {n: tuple(m.reasoning_efforts) for n, m in self.llm.items() if m.reasoning_efforts}

    def context_windows(self) -> dict[str, int]:
        """model name -> context_length, for the models that declare one (the token budget's second source)."""
        return {n: m.context_length for n, m in self.llm.items() if m.context_length}

    def find_llm(self, name: str | None) -> LLMModelInfo | None:
        return self.llm.get(name or "") or self.embeddings.get(name or "") or self.decision.get(name or "")


def _section(raw: Mapping[str, Any], *path: str) -> Any:
    node: Any = raw
    for key in path:
        if not isinstance(node, Mapping):
            return None
        node = node.get(key)
    return node


def _build(
    kind: str,
    items: Any,
    factory: type[_Base],
    problems: list[str],
    warnings: list[str],
    *,
    fixups: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if items is None:
        return out
    if not isinstance(items, list):
        problems.append(f"{kind}: expected a list of models, got {type(items).__name__}")
        return out
    for i, item in enumerate(items):
        where = f"{kind}[{i}]" + (f" ({item.get('name')})" if isinstance(item, dict) and item.get("name") else "")
        if not isinstance(item, dict):
            problems.append(f"{where}: expected a mapping")
            continue
        try:
            data = dict(item)
            for key in ("context_length", "max_output_length"):
                if key in data:
                    data[key] = parse_size(data[key])
            for key in ("tool_use", "reasoning", "vision"):
                if key in data:
                    data[key] = _flag(data[key])
            if fixups:
                fixups(data)
            info = factory.model_validate({k: v for k, v in data.items() if k in factory.model_fields})
        except (ValueError, ValidationError) as exc:
            problems.append(
                f"{where}: {str(exc).splitlines()[0] if isinstance(exc, ValueError) and not isinstance(exc, ValidationError) else _first_error(exc)}"
            )
            continue
        if info.name in out:
            warnings.append(f"{kind}: {info.name!r} is listed twice; the later entry is used")
        out[info.name] = info
    return out


def _first_error(exc: ValidationError) -> str:
    e = exc.errors()[0]
    return f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"


def parse_registry(raw: Any, *, source: str | None = None) -> ModelRegistry:
    """Build a registry from the parsed YAML. Raises ModelRegistryError listing EVERY problem."""
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ModelRegistryError(f"{source or 'models'}: the top level must be a mapping")
    problems: list[str] = []
    warnings: list[str] = []

    def tts_fix(d: dict[str, Any]) -> None:
        # a registry written before the keys were renamed: per_minute_cost was really the price per 1K characters
        if "per_1k_chars_cost" not in d and "per_1m_chars_cost" in d:
            d["per_1k_chars_cost"] = float(d["per_1m_chars_cost"]) / 1000.0

    llm_node = raw.get("llm")
    llm_items = (
        llm_node if isinstance(llm_node, list) else _section(raw, "llm", "chat")
    )  # flat list, or the older llm.chat
    emb_items = raw.get("embeddings") if "embeddings" in raw else _section(raw, "models", "embeddings")
    reg = ModelRegistry(
        llm=_build("llm", llm_items, LLMModelInfo, problems, warnings),
        embeddings=_build("embeddings", emb_items, LLMModelInfo, problems, warnings),
        decision=_build("decision", raw.get("decision"), LLMModelInfo, problems, warnings),
        stt=_build("speech.stt", _section(raw, "speech", "stt"), SttModelInfo, problems, warnings),
        tts=_build("speech.tts", _section(raw, "speech", "tts"), TtsModelInfo, problems, warnings, fixups=tts_fix),
        source=source,
    )
    if _section(raw, "speech", "llm") is not None:
        warnings.append("`llm` is nested under `speech`: move it to the top level (it is ignored there)")
    if problems:
        raise ModelRegistryError(f"{source or 'models'}: {len(problems)} problem(s):\n  " + "\n  ".join(problems))
    reg.warnings = warnings
    return reg


def load_registry(path: str | Path) -> ModelRegistry:
    """Read models.yaml. A missing file gives an EMPTY registry (with a warning), so a deployment without one still
    starts; a malformed file raises ModelRegistryError (a typo in a price must not be silently ignored)."""
    p = Path(path)
    if not p.is_file():
        return ModelRegistry(
            warnings=[f"{p} not found: no model prices (costs will use what the provider reports)"], source=str(p)
        )
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ModelRegistryError(f"{p}: cannot read: {exc}") from exc
    return parse_registry(raw, source=str(p))


# ───────────────────────────────────────────────────────── checks for the configured models

#: roles whose model must call tools: the planner emits a JSON plan, agents act through tools
# A local server has no graded reasoning levels (on/off per request), so any level is accepted for its models.
LOCAL_PROVIDER = LLMProviderName.LOCAL.value
NEEDS_TOOLS = ROUTES_NEEDING_TOOLS  # the routes whose catalogue entry says needs_tools (pai.llm.routes)
NEEDS_VISION = (str(LLMRouteName.VISION),)


def reasoning_notes(
    registry: ModelRegistry, roles: Mapping[str, str], reasoning: Mapping[str, str], kinds: Mapping[str, str]
) -> list[tuple[str, str]]:
    """(route, what happens instead) for every reasoning level its model does not take. ``roles``: route -> model;
    ``kinds``: route -> provider kind. Used by the startup check and by the Settings page."""
    notes: list[tuple[str, str]] = []
    for role, effort in reasoning.items():
        model = roles.get(role) or roles.get(LLMRouteName.DEFAULT, "")
        info = registry.find_llm(model)
        kind = kinds.get(role) or (info.provider if info is not None else None)
        if info is None or effort in info.reasoning_efforts or kind == LOCAL_PROVIDER:
            continue
        used = ReasoningEffort.closest_accepted(effort, info.reasoning_efforts)
        if used is None:
            notes.append((role, f"{str(effort)!r} is ignored: the reasoning of model {model!r} cannot be controlled"))
        else:
            allowed = ", ".join(info.reasoning_efforts)
            notes.append((role, f"model {model!r} takes only [{allowed}], so {used.value!r} is used instead of {str(effort)!r}"))
    return notes


def check_configured(
    registry: ModelRegistry,
    roles: Mapping[str, str],
    *,
    stt: str | None = None,
    tts: str | None = None,
    reasoning: Mapping[str, str] | None = None,
    kinds: Mapping[str, str] | None = None,
) -> list[str]:
    """Human-readable problems with the models the config selects (`roles`: route -> model). Empty list = all good.
    `kinds`: route -> provider kind; a route served by a local-kind provider has only an on/off thinking switch, so its
    reasoning level is never "ignored"."""
    out: list[str] = []
    if not registry.llm and not registry.stt and not registry.tts:
        return out  # no registry loaded: nothing to compare with
    for role, model in roles.items():
        info = registry.find_llm(model)
        if info is None:
            out.append(
                f"{role}: model {model!r} is not in models.yaml, so its cost is only known if the provider reports it"
            )
            continue
        if role in NEEDS_TOOLS and info.tool_use is False:
            out.append(
                f"{role}: model {model!r} has tool_use disabled in models.yaml, but the {role} role needs tool/JSON action support"
            )
        if role in NEEDS_VISION and info.vision is False:
            out.append(f"{role}: model {model!r} has vision disabled in models.yaml, but the {role} role reads images")
        if info.price is None:
            out.append(f"{role}: model {model!r} has no price in models.yaml")
    out.extend(
        f"llm_reasoning.{role}: {note}" for role, note in reasoning_notes(registry, roles, reasoning or {}, kinds or {})
    )
    for kind, name, getter in (("stt", stt, registry.stt_price), ("tts", tts, registry.tts_price)):
        if name and getter(name) is None:
            out.append(f"{kind}: model {name!r} has no price in models.yaml")
    return out


# ───────────────────────────────────────────────────────── report for the admin panel


def registry_report(registry: ModelRegistry, roles: Mapping[str, str]) -> dict[str, Any]:
    """Everything the admin "Models & prices" view shows: the configured roles with what the registry knows about
    them, every model that can be chosen (cheapest first), and the problems found."""

    def llm_row(m: LLMModelInfo) -> dict[str, Any]:
        return {
            "name": m.name,
            "provider": m.provider,
            "tool_use": m.tool_use,
            "reasoning": m.reasoning,
            "vision": m.vision,
            "reasoning_efforts": list(m.reasoning_efforts),
            "context_length": m.context_length,
            "max_output_length": m.max_output_length,
            "input_per_million": m.input_per_million,
            "output_per_million": m.output_per_million,
            "cache_read_per_million": m.cache_read_per_million,
        }

    configured: list[dict[str, Any]] = []
    for role, model in roles.items():
        if not model:
            continue
        row: dict[str, Any] = {"role": role, "model": model, "known": False}
        if role == "stt":
            stt_model = registry.stt.get(model)
            row.update(
                kind="stt",
                known=stt_model is not None,
                per_minute_cost=stt_model.per_minute_cost if stt_model else None,
            )
        elif role == "tts":
            tts_model = registry.tts.get(model)
            row.update(
                kind="tts",
                known=tts_model is not None,
                per_1k_chars_cost=tts_model.per_1k_chars_cost if tts_model else None,
            )
        else:
            llm_model = registry.find_llm(model)
            row.update(
                kind="llm",
                known=llm_model is not None,
                **({k: v for k, v in llm_row(llm_model).items() if k != "name"} if llm_model else {}),
            )
        configured.append(row)

    def price_key(m: LLMModelInfo) -> tuple[bool, float, str]:
        """Cheapest first; models without a known input price sort last, then by name."""
        return (
            m.input_per_million is None,
            (m.input_per_million or 0) + (m.output_per_million or 0),
            m.name,
        )

    stt_sel, tts_sel = roles.get("stt"), roles.get("tts")
    return {
        "source": registry.source,
        "roles": configured,
        "llm": [llm_row(m) for m in sorted(registry.llm.values(), key=price_key)],
        "stt": [
            {"name": m.name, "provider": m.provider, "per_minute_cost": m.per_minute_cost}
            for m in registry.stt.values()
        ],
        "tts": [
            {"name": m.name, "provider": m.provider, "per_1k_chars_cost": m.per_1k_chars_cost}
            for m in registry.tts.values()
        ],
        "warnings": [
            *registry.warnings,
            *check_configured(
                registry, {r: m for r, m in roles.items() if r not in ("stt", "tts") and m}, stt=stt_sel, tts=tts_sel
            ),
        ],
    }
