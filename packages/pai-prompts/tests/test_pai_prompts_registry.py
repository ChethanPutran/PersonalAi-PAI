"""The registry against a temporary prompts folder: render, versions, strict variables, meta checks, frozen cache."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
import yaml

import pai_prompts
from pai_prompts import PromptRegistry, PromptRegistryConfig, PromptTemplate


def _write_prompt(
    root: Path,
    prompt_id: str,
    versions: dict[str, str],
    *,
    current: str,
    variables: dict[str, str] | None = None,
) -> Path:
    folder = root / prompt_id.replace(".", "/")
    folder.mkdir(parents=True, exist_ok=True)
    for version, source in versions.items():
        (folder / f"{version}.j2").write_text(source, encoding="utf-8")
    meta = {
        "id": prompt_id,
        "current": current,
        "variables": variables if variables is not None else {"name": "who to greet"},
        "versions": {v: {"notes": f"version {v}"} for v in versions},
    }
    (folder / "_meta.yaml").write_text(yaml.safe_dump(meta), encoding="utf-8")
    return folder


@pytest.fixture
def root(tmp_path: Path) -> Path:
    _write_prompt(
        tmp_path,
        "chat.greet",
        {"v1.0.0": "Hello {{ name }}!", "v1.1.0": "Hi {{ name }}, welcome."},
        current="v1.1.0",
    )
    return tmp_path


def _registry(root: Path, *, frozen: bool = True, override_versions: dict[str, str] | None = None) -> PromptRegistry:
    return PromptRegistry(
        PromptRegistryConfig(root=str(root), frozen=frozen, override_versions=override_versions or {})
    )


def test_lazy_exports_are_the_registry_classes() -> None:
    from pai_prompts import registry

    assert pai_prompts.PromptRegistry is registry.PromptRegistry
    assert pai_prompts.PromptTemplate is registry.PromptTemplate
    with pytest.raises(AttributeError):
        pai_prompts.__getattr__("NotThere")


def test_renders_the_current_version(root: Path) -> None:
    template = _registry(root).get("chat.greet")
    assert isinstance(template, PromptTemplate)
    assert template.version == "v1.1.0"
    assert template.render(name="Ana") == "Hi Ana, welcome."
    assert template.meta == {"notes": "version v1.1.0"}
    assert len(template.sha256) == 12


def test_explicit_version_and_override(root: Path) -> None:
    assert _registry(root).get("chat.greet", version="v1.0.0").render(name="Ana") == "Hello Ana!"
    pinned = _registry(root, override_versions={"chat.greet": "v1.0.0"})
    assert pinned.get("chat.greet").version == "v1.0.0"
    assert pinned.get("chat.greet", version="v1.1.0").version == "v1.1.0"  # an explicit argument beats the override


def test_versions_and_current(root: Path) -> None:
    reg = _registry(root)
    assert reg.current_version("chat.greet") == "v1.1.0"
    assert sorted(reg.list_versions("chat.greet")) == ["v1.0.0", "v1.1.0"]
    assert reg.load_meta("chat.greet")["id"] == "chat.greet"
    assert reg._load_meta("chat.greet") == reg.load_meta("chat.greet")


def test_missing_variable_raises_value_error(root: Path) -> None:
    template = _registry(root).get("chat.greet")
    with pytest.raises(ValueError, match=r"chat\.greet@v1\.1\.0: missing variable.*Declared variables"):
        template.render()


def test_undeclared_version_and_missing_files(root: Path, tmp_path: Path) -> None:
    reg = _registry(root)
    with pytest.raises(KeyError, match="not declared"):
        reg.get("chat.greet", version="v9.9.9")
    with pytest.raises(FileNotFoundError, match=r"No _meta\.yaml"):
        reg.get("chat.nothing")
    (root / "chat/greet/v1.1.0.j2").unlink()
    with pytest.raises(FileNotFoundError, match="template file missing"):
        reg.get("chat.greet")
    with pytest.raises(FileNotFoundError, match="Prompt root not found"):
        _registry(tmp_path / "absent")


def test_meta_without_current_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "bad" / "meta"
    folder.mkdir(parents=True)
    (folder / "_meta.yaml").write_text("versions: {}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing 'current'"):
        _registry(tmp_path).get("bad.meta")


def test_undeclared_variables(tmp_path: Path) -> None:
    _write_prompt(
        tmp_path,
        "plan.make",
        {"v1.0.0": "{{ goal }} {{ extra }}{% for x in items %}{{ loop.index }}{{ x }}{% endfor %}"},
        current="v1.0.0",
        variables={"goal": "", "items": ""},
    )
    reg = _registry(tmp_path)
    # `x` is a loop variable, not an input: the regex-level check reports it, as PAI's startup check always has.
    assert reg.undeclared_variables("plan.make") == ["extra", "x"]
    assert reg.undeclared_variables("plan.make", ignore=frozenset()) == ["extra", "loop", "x"]


def test_frozen_cache_ignores_edits(root: Path) -> None:
    reg = _registry(root, frozen=True)
    assert reg.get("chat.greet").render(name="A") == "Hi A, welcome."
    (root / "chat/greet/v1.1.0.j2").write_text("Changed {{ name }}", encoding="utf-8")
    assert reg.get("chat.greet").render(name="A") == "Hi A, welcome."


def test_dev_mode_reloads_and_warns_without_a_version_bump(root: Path, caplog: pytest.LogCaptureFixture) -> None:
    reg = _registry(root, frozen=False)
    first = reg.get("chat.greet")
    (root / "chat/greet/v1.1.0.j2").write_text("Changed {{ name }}", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="pai_prompts.registry"):
        second = reg.get("chat.greet")
    assert second.render(name="A") == "Changed A"
    assert second.sha256 != first.sha256
    assert "without a version bump" in caplog.text
