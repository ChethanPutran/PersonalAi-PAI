"""Every font size in the admin console comes from the type scale in tokens.css (rem, driven by one fluid root size)."""

import re
from pathlib import Path

STATIC = Path(__file__).parent.parent.parent / "src" / "pai" / "api" / "admin" / "static"
CSS = sorted((STATIC / "css").glob("*.css"))


def test_the_root_size_follows_the_window_width_and_height():
    base = (STATIC / "css" / "base.css").read_text()
    m = re.search(r"html\s*\{\s*font-size:\s*clamp\(([^;]+)\);", base)
    assert m and "vw" in m.group(1) and "vh" in m.group(1), "html font-size must be a clamp() of vw and vh"


def test_scale_defines_every_heading_and_text_role():
    tokens = (STATIC / "css" / "tokens.css").read_text()
    for name in ("2xs", "xs", "sm", "md", "lg", "h1", "h2", "h3", "h4", "h5", "title", "display"):
        assert re.search(rf"--fs-{name}:\s*[\d.]+rem|--fs-{name}:\s*var\(", tokens), (
            f"--fs-{name} missing or not in rem"
        )


def test_no_stylesheet_hardcodes_a_font_size():
    bad = []
    for f in CSS:
        if f.name == "tokens.css":
            continue
        for n, line in enumerate(f.read_text().splitlines(), 1):
            for m in re.finditer(r"font-size:\s*([^;}]+)", line):
                v = m.group(1).strip()
                if not (
                    v.startswith("var(--fs-")
                    or v.startswith("max(16px, var(--fs-")
                    or v == "inherit"
                    or v.startswith("clamp(13px, calc(9px")
                ):
                    bad.append(f"{f.name}:{n}: font-size: {v}")
            for m in re.finditer(r"font:\s*([^;}]+)", line):
                if re.search(r"\d+(\.\d+)?(px|em|rem)\b", m.group(1)):
                    bad.append(f"{f.name}:{n}: font: {m.group(1).strip()}")
    assert not bad, "use a --fs-* token instead:\n" + "\n".join(bad)


def test_controls_take_their_size_from_the_shared_tokens():
    comp = (STATIC / "css" / "components.css").read_text()
    for rule in (
        r"\.btn \{[^}]*height: var\(--ctl-md\)",
        r"\.btn\.sm \{[^}]*height: var\(--ctl-sm\)",
        r"\.input, \.select, \.textarea \{[^}]*height: var\(--ctl-md\)",
        r"\.chip \{[^}]*height: var\(--chip-h\)",
        r"\.tab \{ height: var\(--tab-h\)",
        r"input\[type=\"checkbox\"\] \{[^}]*width: var\(--check\)",
    ):
        assert re.search(rule, comp), f"components.css no longer uses the control tokens for {rule}"
    hud = (STATIC / "css" / "hud.css").read_text()
    assert not re.search(r"\.btn(\.sm|\.icon)?\s*\{[^}]*\b(height|width):", hud), (
        "hud.css must not redefine button sizes"
    )
    assert not re.search(r"\.toolbar \.input[^{]*\{[^}]*height:\s*\d", comp), (
        "toolbar fields must not get their own height"
    )


def test_spacing_uses_the_scale():
    bad = []
    for f in CSS:
        if f.name == "tokens.css":
            continue
        for n, line in enumerate(f.read_text().splitlines(), 1):
            for m in re.finditer(r"\b(padding|margin|gap)(-[a-z]+)?:\s*([^;}]+)", line):
                if re.search(
                    r"(?<![\w.#-])[1-9]\d*(\.\d+)?px", re.sub(r"calc\([^)]*\)", "", m.group(3))
                ) and "auto" not in m.group(3):
                    bad.append(f"{f.name}:{n}: {m.group(0)}")
    assert not bad, "use --s-* spacing tokens:\n" + "\n".join(bad)
