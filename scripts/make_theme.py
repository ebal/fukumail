#!/usr/bin/env python3
"""Generate a complete FukuMail theme file from a small palette.

Every theme must define every token (see docs/themes.md). Writing ~50 values by hand is
error-prone, so the bundled community-palette themes are produced from a dozen colours:

    python3 scripts/make_theme.py            # regenerate the bundled themes
    python3 scripts/make_theme.py --print nord

To make your own, copy an entry in PALETTES, run the script, and move the file from
app/static/themes/ to data/themes/ (or just hand-edit any theme file).
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "app", "static", "themes")


def rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def hexc(c):
    return "#" + "".join(f"{max(0, min(255, round(v))):02x}" for v in c)


def mix(a, b, t):
    """t of colour a over colour b."""
    a, b = rgb(a), rgb(b)
    return hexc(tuple(a[i] * t + b[i] * (1 - t) for i in range(3)))


def luminance(h):
    c = [v / 255 for v in rgb(h)]
    c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def ratio(a, b):
    """WCAG contrast ratio of two colours (1 to 21)."""
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


AA = 4.5          # WCAG AA for normal-size text: faint text (--text-3) and button labels
SECONDARY = 6.0   # --text-2 aims here, a visible step above --text-3 ...


def secondary_need(text, backgrounds):
    """... but never past halfway to --text, so the three text tiers stay apart even in a
    theme whose main text has little contrast to spare."""
    return min(SECONDARY, (AA + min(ratio(text, b) for b in backgrounds)) / 2)


def readable(fg, backgrounds, *towards, need=AA):
    """fg, moved only as far as needed toward each colour in `towards` (in turn) until its
    contrast on every background reaches `need`. Keeps the theme's hue where it can."""
    for target in towards:
        for i in range(101):
            c = mix(target, fg, i / 100)
            if min(ratio(c, b) for b in backgrounds) >= need:
                return c
        fg = target
    return fg


def rgba(h, alpha):
    r, g, b = rgb(h)
    return f"rgba({r}, {g}, {b}, {alpha})"


# Palettes: background ramp, text ramp, accent, status colours, and eight tag colours
# (lavender, mint, peach, sky, butter, rose, sage, lilac in the default theme).
# flat=True: no coloured shapes behind the sign-in page.
PALETTES = {
    "classic-light": dict(
        name="Classic light", mode="light", author="FukuMail", flat=True,
        description="White and neutral grey, a blue accent and clear colours. No pastels.",
        bg="#f4f5f7", sidebar="#eef0f3", surface="#ffffff", surface2="#f3f4f6", border="#dcdfe4",
        text="#1d2025", text2="#4a505a", text3="#6b717c",
        accent="#1f6fd1", accent_strong="#1557a8", danger="#c8322b", success="#1d7f3c", warn="#a55f00",
        tags=["#6b4fc8", "#1d8a42", "#e06a0c", "#1f6fd1", "#d49a00", "#d33a32", "#0f8c84", "#c02a6f"]),
    "classic-dark": dict(
        name="Classic dark", mode="dark", author="FukuMail", flat=True,
        description="Neutral dark grey, a blue accent and clear colours. No pastels.",
        bg="#1c1d20", sidebar="#18191b", surface="#222326", surface2="#2a2b2f", border="#35363b",
        text="#e7e9ec", text2="#b9bdc4", text3="#959aa3",
        accent="#6ea8f7", accent_strong="#9cc3fa", danger="#f2837a", success="#79c78f", warn="#f2c75c",
        tags=["#a993e6", "#79c78f", "#f5a46a", "#6ea8f7", "#f2c75c", "#f2837a", "#5fcdc2", "#ef8fbd"]),
    "dracula": dict(
        name="Dracula", mode="dark", author="FukuMail (Dracula palette, draculatheme.com, MIT)",
        description="The classic purple-and-pink night palette.",
        bg="#282a36", sidebar="#21222c", surface="#2c2e3b", surface2="#343746", border="#3a3d4f",
        text="#f8f8f2", text2="#c3c6d6", text3="#7c84a8",
        accent="#bd93f9", accent_strong="#d6bcfc", danger="#ff6e6e", success="#50fa7b", warn="#f1fa8c",
        tags=["#bd93f9", "#50fa7b", "#ffb86c", "#8be9fd", "#f1fa8c", "#ff79c6", "#a4d4a1", "#d6acff"]),
    "solarized-light": dict(
        name="Solarized Light", mode="light", author="FukuMail (Solarized palette by Ethan Schoonover, MIT)",
        description="Precise, low-contrast warm paper.",
        bg="#fdf6e3", sidebar="#eee8d5", surface="#fffbee", surface2="#f5efdc", border="#e6dfc8",
        text="#073642", text2="#586e75", text3="#93a1a1",
        accent="#268bd2", accent_strong="#1a6aa3", danger="#dc322f", success="#859900", warn="#b58900",
        tags=["#6c71c4", "#2aa198", "#cb4b16", "#268bd2", "#b58900", "#d33682", "#859900", "#9e6ac4"]),
    "solarized-dark": dict(
        name="Solarized Dark", mode="dark", author="FukuMail (Solarized palette by Ethan Schoonover, MIT)",
        description="Solarized's deep teal night.",
        bg="#002b36", sidebar="#00232c", surface="#073642", surface2="#0b3f4c", border="#124855",
        text="#eee8d5", text2="#93a1a1", text3="#657b83",
        accent="#268bd2", accent_strong="#6fb3e3", danger="#ef6461", success="#a3b52a", warn="#d4a72c",
        tags=["#6c71c4", "#2aa198", "#cb4b16", "#268bd2", "#b58900", "#d33682", "#859900", "#9e6ac4"]),
    "nord": dict(
        name="Nord", mode="dark", author="FukuMail (Nord palette, nordtheme.com, MIT)",
        description="Arctic, north-bluish calm.",
        bg="#2e3440", sidebar="#2a2f3a", surface="#3b4252", surface2="#434c5e", border="#4c566a",
        text="#eceff4", text2="#d8dee9", text3="#8c96a8",
        accent="#88c0d0", accent_strong="#a9d4e0", danger="#d68991", success="#a3be8c", warn="#ebcb8b",
        tags=["#b48ead", "#a3be8c", "#d08770", "#81a1c1", "#ebcb8b", "#bf616a", "#8fbcbb", "#c895bf"]),
    "nord-light": dict(
        name="Nord Snow", mode="light", author="FukuMail (Nord palette, nordtheme.com, MIT)",
        description="Nord's snow storm in daylight.",
        bg="#eceff4", sidebar="#e5e9f0", surface="#f7f9fb", surface2="#e9edf3", border="#d8dee9",
        text="#2e3440", text2="#4c566a", text3="#7b8497",
        accent="#5e81ac", accent_strong="#40618a", danger="#bf616a", success="#5f8a4a", warn="#b7892a",
        tags=["#b48ead", "#a3be8c", "#d08770", "#81a1c1", "#ebcb8b", "#bf616a", "#8fbcbb", "#c895bf"]),
    "gruvbox-dark": dict(
        name="Gruvbox Dark", mode="dark", author="FukuMail (gruvbox palette by Pavel Pertsev, MIT)",
        description="Retro groove, warm and earthy.",
        bg="#282828", sidebar="#232323", surface="#32302f", surface2="#3c3836", border="#45403d",
        text="#ebdbb2", text2="#d5c4a1", text3="#928374",
        accent="#fabd2f", accent_strong="#fcd468", danger="#fb4934", success="#b8bb26", warn="#fe8019",
        tags=["#d3869b", "#8ec07c", "#fe8019", "#83a598", "#fabd2f", "#fb4934", "#b8bb26", "#c58fb2"]),
    "gruvbox-light": dict(
        name="Gruvbox Light", mode="light", author="FukuMail (gruvbox palette by Pavel Pertsev, MIT)",
        description="Gruvbox on parchment.",
        bg="#fbf1c7", sidebar="#f2e5bc", surface="#fdf6d8", surface2="#f2e5bc", border="#e6d5a8",
        text="#3c3836", text2="#665c54", text3="#928374",
        accent="#af3a03", accent_strong="#8a2e02", danger="#9d0006", success="#79740e", warn="#b57614",
        tags=["#8f3f71", "#427b58", "#af3a03", "#076678", "#b57614", "#9d0006", "#79740e", "#a35c8f"]),
    "catppuccin-latte": dict(
        name="Catppuccin Latte", mode="light", author="FukuMail (Catppuccin palette, catppuccin.com, MIT)",
        description="Soothing pastel latte.",
        bg="#eff1f5", sidebar="#e6e9ef", surface="#f8f9fb", surface2="#e9ecf2", border="#dce0e8",
        text="#4c4f69", text2="#6c6f85", text3="#9ca0b0",
        accent="#8839ef", accent_strong="#6a1fd0", danger="#d20f39", success="#40a02b", warn="#df8e1d",
        tags=["#7287fd", "#40a02b", "#fe640b", "#1e66f5", "#df8e1d", "#ea76cb", "#179299", "#8839ef"]),
    "catppuccin-mocha": dict(
        name="Catppuccin Mocha", mode="dark", author="FukuMail (Catppuccin palette, catppuccin.com, MIT)",
        description="Soothing pastel mocha.",
        bg="#1e1e2e", sidebar="#181825", surface="#242436", surface2="#313244", border="#363849",
        text="#cdd6f4", text2="#a6adc8", text3="#7f849c",
        accent="#cba6f7", accent_strong="#dcc4fa", danger="#f38ba8", success="#a6e3a1", warn="#f9e2af",
        tags=["#b4befe", "#a6e3a1", "#fab387", "#89b4fa", "#f9e2af", "#f38ba8", "#94e2d5", "#f5c2e7"]),
    "rose-pine": dict(
        name="Rosé Pine", mode="dark", author="FukuMail (Rosé Pine palette, rosepinetheme.com, MIT)",
        description="All natural pine, faux fur and a bit of soho vibes.",
        bg="#191724", sidebar="#16141f", surface="#1f1d2e", surface2="#26233a", border="#2a2740",
        text="#e0def4", text2="#908caa", text3="#6e6a86",
        accent="#ebbcba", accent_strong="#f3d6d5", danger="#eb6f92", success="#9ccfd8", warn="#f6c177",
        tags=["#c4a7e7", "#9ccfd8", "#f6c177", "#31748f", "#f6c177", "#eb6f92", "#9ccfd8", "#ebbcba"]),
    "rose-pine-dawn": dict(
        name="Rosé Pine Dawn", mode="light", author="FukuMail (Rosé Pine palette, rosepinetheme.com, MIT)",
        description="Rosé Pine at sunrise.",
        bg="#faf4ed", sidebar="#f2e9e1", surface="#fffaf3", surface2="#f4ede8", border="#e9dfd6",
        text="#575279", text2="#797593", text3="#9893a5",
        accent="#d7827e", accent_strong="#b4637a", danger="#b4637a", success="#286983", warn="#ea9d34",
        tags=["#907aa9", "#56949f", "#ea9d34", "#286983", "#ea9d34", "#b4637a", "#56949f", "#d7827e"]),
    "tokyo-night": dict(
        name="Tokyo Night", mode="dark", author="FukuMail (Tokyo Night palette by enkia, MIT)",
        description="The lights of downtown Tokyo at night.",
        bg="#1a1b26", sidebar="#16161e", surface="#1f2335", surface2="#292e42", border="#2a2f45",
        text="#c0caf5", text2="#a9b1d6", text3="#565f89",
        accent="#7aa2f7", accent_strong="#a4c0fa", danger="#f7768e", success="#9ece6a", warn="#e0af68",
        tags=["#bb9af7", "#9ece6a", "#ff9e64", "#7dcfff", "#e0af68", "#f7768e", "#73daca", "#c0a1f7"]),
}


def build(pid, p):
    dark = p["mode"] == "dark"
    bg = p["bg"]
    edge = "#ffffff" if dark else "#000000"
    soft = lambda c: mix(c, p["surface"], 0.18 if dark else 0.14)  # noqa: E731
    # Text on accent-coloured buttons must be readable: deepen the accent toward accent_strong.
    contrast = p["bg"] if dark else "#ffffff"
    accent = readable(p["accent"], [contrast], p["accent_strong"], edge)
    # Accent is link text on surfaces too, and danger is error text on its soft background:
    # both have to read on what they sit on, not only under a button label.
    accent = readable(accent, [p["surface"], p["sidebar"], bg], p["accent_strong"], edge)
    danger = readable(p["danger"], [p["surface"], bg], edge)
    if dark:
        accent_soft = mix(accent, p["surface"], 0.2)
        surface3 = mix(accent, p["surface"], 0.16)
        pairs = [(mix(c, p["surface"], 0.22), mix(c, "#ffffff", 0.85)) for c in p["tags"]]
        shadow1 = "0 1px 2px rgba(0, 0, 0, 0.25)"
        shadow2 = "0 24px 50px -18px rgba(0, 0, 0, 0.65), 0 2px 8px rgba(0, 0, 0, 0.3)"
        scrim = "rgba(5, 4, 10, 0.55)"
        paper = "#f4f2ee"
        blobs = [mix(p["tags"][0], bg, 0.25), mix(p["tags"][5], bg, 0.22), mix(p["tags"][1], bg, 0.2)]
    else:
        accent_soft = mix(accent, p["surface"], 0.14)
        surface3 = mix(accent, p["surface"], 0.12)
        pairs = [(mix(c, p["surface"], 0.2), mix(c, "#000000", 0.72)) for c in p["tags"]]
        shadow1 = f"0 1px 2px {rgba(p['text'], 0.04)}, 0 1px 3px {rgba(p['text'], 0.05)}"
        shadow2 = f"0 18px 40px -16px {rgba(p['text'], 0.22)}, 0 2px 6px {rgba(p['text'], 0.05)}"
        scrim = rgba(p["text"], 0.28)
        paper = "#ffffff"
        blobs = [mix(p["tags"][0], bg, 0.22), mix(p["tags"][2], bg, 0.2), mix(p["tags"][1], bg, 0.2)]
    # Secondary and faint text (dates, hints) must be readable on every surface they sit
    # on, selected and checked rows included: move them toward the main text colour.
    surfaces = [bg, p["sidebar"], p["surface"], p["surface2"], surface3, accent_soft]
    # Tag text must be readable on its own tag colour, and as text on the sidebar and the
    # list (folder names take these colours too).
    edge = "#ffffff" if dark else "#000000"
    pairs = [(b, readable(f, [b, p["sidebar"], p["surface"], bg], edge)) for b, f in pairs]
    if p.get("flat"):
        blobs = [bg, bg, bg]                     # no coloured shapes behind the sign-in page
    text2 = readable(p["text2"], surfaces, p["text"], need=secondary_need(p["text"], surfaces))
    text3 = readable(p["text3"], surfaces, p["text"])
    lines = [
        "/*",
        f" * @name  {p['name']}",
        f" * @mode  {p['mode']}",
        f" * @author {p['author']}",
        f" * @description {p['description']}",
        " *",
        " * Generated by scripts/make_theme.py. Edit the palette there, or copy this file to",
        " * data/themes/ and change any value by hand (see docs/themes.md).",
        " */",
        ":root {",
        f"  color-scheme: {p['mode']};",
        "",
        f"  --bg: {bg};",
        f"  --sidebar: {p['sidebar']};",
        f"  --surface: {p['surface']};",
        f"  --surface-2: {p['surface2']};",
        f"  --surface-3: {surface3};",
        f"  --border: {p['border']};",
        f"  --border-strong: {mix(p['text3'], p['border'], 0.35)};",
        "",
        f"  --text: {p['text']};",
        f"  --text-2: {text2};",
        f"  --text-3: {text3};",
        "",
        f"  --accent: {accent};",
        f"  --accent-strong: {p['accent_strong']};",
        f"  --accent-soft: {accent_soft};",
        f"  --accent-contrast: {contrast};",
        "",
        f"  --danger: {danger};",
        f"  --danger-soft: {soft(danger)};",
        f"  --success: {p['success']};",
        f"  --success-soft: {soft(p['success'])};",
        f"  --warn: {p['warn']};",
        f"  --warn-soft: {soft(p['warn'])};",
        "",
        f"  --paper: {paper};",
        f"  --paper-border: {p['border']};",
        f"  --scrim: {scrim};",
        "",
        f"  --shadow-1: {shadow1};",
        f"  --shadow-2: {shadow2};",
        f"  --ring: 0 0 0 3px {rgba(accent, 0.35)};",
        "",
    ]
    for i, (b, f) in enumerate(pairs):
        lines.append(f"  --p{i}-bg: {b}; --p{i}-fg: {f};")
    lines += ["", f"  --blob-1: {blobs[0]};", f"  --blob-2: {blobs[1]};", f"  --blob-3: {blobs[2]};", "}", ""]
    # Generation fails loudly rather than ship a theme with AA-failing text pairs.
    fails = []
    for name, fg, bgs in [("--text", p["text"], surfaces), ("--text-2", text2, surfaces),
                          ("--text-3", text3, surfaces), ("--accent", accent, [p["surface"], p["sidebar"], bg]),
                          ("--accent-contrast", contrast, [accent]), ("--danger", danger, [p["surface"], bg])]:
        for b in bgs:
            if ratio(fg, b) < AA:
                fails.append(f"{name} on {b}: {ratio(fg, b):.2f}")
    if fails:
        raise RuntimeError(f"{pid}: theme fails WCAG AA (" + ", ".join(fails) + ")")
    return "\n".join(lines)


def main(argv):
    if len(argv) > 2 and argv[1] == "--print":
        print(build(argv[2], PALETTES[argv[2]]))
        return 0
    for pid, p in PALETTES.items():
        with open(os.path.join(OUT, f"{pid}.css"), "w", encoding="utf-8") as fh:
            fh.write(build(pid, p))
        print(f"wrote {pid}.css")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
