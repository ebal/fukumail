# Themes

A theme is one CSS file that sets design tokens (CSS custom properties). The layout CSS
only ever uses these tokens, so a theme can't break the layout.

## Make your own

```bash
mkdir -p data/themes
cp app/static/themes/light.css data/themes/mint.css
```

Edit the header and the colours:

```css
/*
 * @name  Mint
 * @mode  light
 * @author you
 */
:root {
  --bg: #f3f8f5;
  --accent: #5fb49c;
  /* … */
}
```

Reload the app. The theme appears in **Settings → Appearance** with the id `user-mint`.
You can make it everyone's default in the admin area (**General → Default theme**) or in
`config.yaml` (`app.default_theme: user-mint`).

To change only a few colours, import a built-in theme first, as `sakura.css` does:

```css
@import url("/static/themes/light.css");
:root { --accent: #e08aa3; }
```

`@mode` is `light` or `dark`. It tells the light/dark toggle and the "Match system" choice
which kind of theme this is.

"Match system" shows one light and one dark theme, following the device. Each person picks
the pair in **Settings → Appearance** (the moon/sun button switches between the same two).
The admin sets the pair for everyone else (**General → Match system: light / dark**, or
`app.default_theme_light` and `app.default_theme_dark` in `config.yaml`).

## Generate one from a palette

`scripts/make_theme.py` turns about a dozen colours into a complete theme file, so you
can't miss a token. The bundled Dracula, Solarized, Nord, Gruvbox, Catppuccin, Rosé
Pine and Tokyo Night themes are made this way:

```bash
python3 scripts/make_theme.py --print nord > data/themes/my-nord.css   # start from one
python3 scripts/make_theme.py                                          # regenerate all bundled themes
```

Add an entry to `PALETTES` in the script for a new palette. Each theme says whether
it is light or dark (`@mode dark` in its header comment), and the Appearance settings put it in the
right group. The moon/sun button switches between the light and dark themes a person
picked last.

## Tokens

| Token | Used for |
| --- | --- |
| `--bg` | Page background, reading pane |
| `--sidebar` | Folder sidebar |
| `--surface`, `--surface-2`, `--surface-3` | Cards and lists, hover, selected row |
| `--border`, `--border-strong` | Hairlines, inputs |
| `--text`, `--text-2`, `--text-3` | Primary, secondary and faint text |
| `--accent`, `--accent-strong`, `--accent-soft`, `--accent-contrast` | Buttons, links, highlights, text on accent |
| `--danger`, `--success`, `--warn` (+ `-soft`) | Status colours |
| `--paper`, `--paper-border` | Background behind HTML email |
| `--scrim` | Behind dialogs |
| `--shadow-1`, `--shadow-2`, `--ring` | Elevation and focus ring |
| `--p0-bg` … `--p7-bg`, `--p0-fg` … `--p7-fg` | The eight pastel pairs for tags and avatars |
| `--blob-1` … `--blob-3` | The soft background shapes on the sign-in page |

Keep text readable (WCAG AA). Text sits on `--bg`, `--sidebar`, `--surface`,
`--surface-2`, `--surface-3` (selected row) and `--accent-soft` (checked row), so check
each:

- `--text-3` (dates, hints): at least 4.5:1 on all of them.
- `--text-2`: a clear step above that, about 6:1 (or halfway to `--text` when the main
  text has less to spare).
- `--accent-contrast` on `--accent` (button labels): at least 4.5:1.

`make_theme.py` does this for you: it moves `--text-2`, `--text-3` and `--accent` only as
far as they need to go, toward `--text` and `--accent-strong`, so the theme keeps its hues.
