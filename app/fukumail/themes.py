"""Themes are plain CSS files that set the design tokens (CSS custom properties).

Built-in: static/themes/*.css.  Your own: /data/themes/*.css.
The first comment block describes the theme:

    /*
     * @name  Sakura
     * @mode  light          (light or dark: used for "auto" and the email frame)
     * @author you
     */
"""
import os
import re

STATIC_THEMES = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "themes")
USER_THEMES = os.path.join(os.environ.get("FUKUMAIL_DATA", "/data"), "themes")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,40}\.css")   # used with fullmatch


def _meta(path):
    try:
        with open(path, encoding="utf-8") as fh:
            head = fh.read(2000)
    except OSError:
        return {}
    return dict(re.findall(r"@(name|mode|author|description)\s+([^\n*]+)", head))


def list_themes():
    out = []
    for base, origin, url in ((STATIC_THEMES, "builtin", "/static/themes/"), (USER_THEMES, "user", "/themes/user/")):
        if not os.path.isdir(base):
            continue
        for fname in sorted(os.listdir(base)):
            if not NAME_RE.fullmatch(fname):
                continue
            meta = _meta(os.path.join(base, fname))
            tid = fname[:-4] if origin == "builtin" else "user-" + fname[:-4]
            out.append({
                "id": tid, "name": meta.get("name", fname[:-4]).strip(),
                "mode": meta.get("mode", "light").strip(), "author": meta.get("author", "").strip(),
                "origin": origin, "url": url + fname,
            })
    # the two defaults first, then the rest by name
    first = {"light": 0, "dark": 1}
    out.sort(key=lambda t: (t["origin"] != "builtin", first.get(t["id"], 2), t["name"].lower()))
    return out


def user_theme_path(fname):
    if not NAME_RE.fullmatch(fname):
        return None
    base = os.path.realpath(USER_THEMES)
    path = os.path.realpath(os.path.join(base, fname))
    if not path.startswith(base + os.sep):   # never outside the themes folder
        return None
    return path if os.path.isfile(path) else None
