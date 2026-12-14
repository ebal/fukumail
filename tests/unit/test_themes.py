"""Every shipped theme must keep WCAG AA for the pairs the app relies on.

The pairs are the ones a person's eye uses as text: the three text tiers on every surface,
the accent as link text, the accent-contrast label on accent buttons, and danger as error
text on surfaces. (danger-soft backgrounds carry text mixed toward --text in the CSS, not
raw --danger, so they are not checked here.) Run after every theme change:

    scripts/test.sh unit
"""
import os
import re
import pathlib

import pytest

THEMES = pathlib.Path(os.environ.get("FUKUMAIL_APP", "app")) / "static" / "themes"


def tokens(path):
    """The :root tokens of a theme, following @import so extension themes (sakura) are
    checked with the tokens they inherit."""
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\s*@import\s+url\(\"/static/themes/([\w-]+)\.css\"\)", line)
        if m:
            out.update(tokens(path.parent / (m.group(1) + ".css")))
        for name, value in re.findall(r"(--[\w-]+):\s*([^;]+);", line):
            out[name] = value.strip()
    return out


def rgb(h):
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def luminance(h):
    c = [v / 255 for v in rgb(h)]
    c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def ratio(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


AA = 4.5
PAIRS = [("--text", "--surface"), ("--text", "--sidebar"), ("--text", "--bg"),
         ("--text-2", "--surface"), ("--text-3", "--surface"), ("--text-3", "--sidebar"),
         ("--accent", "--surface"), ("--accent", "--sidebar"),
         ("--accent-contrast", "--accent"), ("--danger", "--surface"), ("--danger", "--bg")]


@pytest.mark.parametrize("path", sorted(THEMES.glob("*.css")), ids=lambda p: p.stem)
def test_theme_passes_wcag_aa(path):
    tok = tokens(path)
    for fg, bg in PAIRS:
        assert fg in tok and bg in tok, f"{path.name} is missing {fg} or {bg}"
        r = ratio(tok[fg], tok[bg])
        assert r >= AA, f"{path.name}: {fg} on {bg} is {r:.2f}, needs {AA}"
