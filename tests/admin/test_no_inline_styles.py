"""The admin CSP is `style-src 'self'`: a view that writes an inline `style` attribute loses its layout (ISS-0319)."""

import re
from pathlib import Path

VIEWS = Path(__file__).parents[2] / "src/pai/api/admin/static/js/views"
# `style: '...'` / `style: `...`` as an h() attribute (a CSSOM write such as `el.style.width = x` is fine)
INLINE = re.compile(r"""\bstyle\s*:\s*['"`]""")


def test_views_do_not_set_a_style_attribute():
    offenders = [
        f"{p.name}:{n}"
        for p in sorted(VIEWS.glob("*.js"))
        for n, line in enumerate(p.read_text().splitlines(), 1)
        if INLINE.search(line)
    ]
    assert not offenders, (
        "inline style attributes are blocked by the admin CSP; use a class in css/*.css: " + ", ".join(offenders)
    )
