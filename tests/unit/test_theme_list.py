"""The theme list: what the header comment says, the defaults first, and only safe file
names from the person's own themes folder."""
from fukumail import themes


def test_builtin_themes_light_and_dark_first(monkeypatch, tmp_path):
    monkeypatch.setattr(themes, "USER_THEMES", str(tmp_path / "none"))
    found = themes.list_themes()
    assert [t["id"] for t in found[:2]] == ["light", "dark"]
    assert all(t["origin"] == "builtin" and t["url"] == f"/static/themes/{t['id']}.css" for t in found)
    assert {t["mode"] for t in found} <= {"light", "dark"} and all(t["name"] for t in found)
    rest = [t["name"].lower() for t in found[2:]]
    assert rest == sorted(rest)


def test_user_themes_come_after_with_their_header(monkeypatch, tmp_path):
    (tmp_path / "mint.css").write_text("/*\n * @name  Mint  \n * @mode dark\n * @author Ann\n */\n:root{}")
    (tmp_path / "plain.css").write_text(":root{}")
    (tmp_path / "Bad Name.css").write_text(":root{}")
    (tmp_path / "notes.txt").write_text("")
    (tmp_path / "folder.css").mkdir()                    # a safe name, but it can't be read
    monkeypatch.setattr(themes, "USER_THEMES", str(tmp_path))
    mine = [t for t in themes.list_themes() if t["origin"] == "user"]
    assert mine == [
        {"id": "user-folder", "name": "folder", "mode": "light", "author": "", "origin": "user", "url": "/themes/user/folder.css"},
        {"id": "user-mint", "name": "Mint", "mode": "dark", "author": "Ann", "origin": "user", "url": "/themes/user/mint.css"},
        {"id": "user-plain", "name": "plain", "mode": "light", "author": "", "origin": "user", "url": "/themes/user/plain.css"},
    ]
    assert themes.list_themes()[-3:] == mine
