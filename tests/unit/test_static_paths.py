"""File names from the address bar never reach a file outside their folder."""
import pytest

from conftest import ROOT  # noqa: F401  (puts the app on sys.path)
from fukumail import themes  # noqa: E402

BAD = ["../config.css", "..%2fx.css", "a.css\n", "a.css/../../b.css", "/etc/x.css", "A.css", "a.js", ""]


@pytest.fixture
def theme_dir(tmp_path, monkeypatch):
    (tmp_path / "mint.css").write_text(":root{}")
    (tmp_path.parent / "outside.css").write_text(":root{}")
    monkeypatch.setattr(themes, "USER_THEMES", str(tmp_path))
    return tmp_path


def test_user_theme_found(theme_dir):
    assert themes.user_theme_path("mint.css") == str((theme_dir / "mint.css").resolve())
    assert themes.user_theme_path("missing.css") is None


@pytest.mark.parametrize("name", BAD + ["../outside.css"])
def test_user_theme_refuses(theme_dir, name):
    assert themes.user_theme_path(name) is None


def test_user_theme_refuses_link_out(theme_dir):
    # A link in the themes folder that points elsewhere is not served either.
    (theme_dir / "sneaky.css").symlink_to(theme_dir.parent / "outside.css")
    assert themes.user_theme_path("sneaky.css") is None
