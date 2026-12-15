"""Preferences: a value of the wrong shape is refused when saved (400), not left to break
sending or the folder buttons later (500)."""
import pytest
from fastapi import HTTPException

from fukumail import service


@pytest.mark.parametrize(("key", "value"), [
    ("identities", [{"id": "a", "name": "Desk", "email": "desk@example.com", "default": True, "smtp": 3}]),
    ("identities", []),
    ("signatures", [{"id": "s", "name": "Work", "text": "--\nMe"}]),
    ("folder_actions", {"1": {"archive": "Archive", "delete": "permanent", "junk_keywords": True}}),
    ("plugin_prefs", {"conversations": {"on": True}, "third-party": 3}),
    ("nav_collapsed", ["1:INBOX", "tags"]),
    ("row_actions", ["archive", "trash"]),
    ("display_name", "Ada"),
    ("font_scale", 1.1),
    ("prefetch", 50),
    ("confirm_delete", False),
    ("theme", "dark"),
    ("identities", None),
    ("reading_pane", "right"),
    ("reading_pane", "bottom"),
    ("reading_pane", "off"),
])
def test_good_shapes_pass(key, value):
    service.check_pref(key, value)


@pytest.mark.parametrize(("key", "value"), [
    ("identities", ["x"]),
    ("identities", {"id": "a"}),
    ("identities", [{"email": 5}]),
    ("signatures", "hello"),
    ("folder_actions", [1]),
    ("folder_actions", {"1": "Archive"}),
    ("plugin_prefs", "on"),
    ("nav_collapsed", "1:INBOX"),
    ("folders_hidden", [1, 2]),
    ("display_name", {"first": "Ada"}),
    ("theme", ["dark"]),
    ("prefetch", {"n": 50}),
])
def test_bad_shapes_refused(key, value):
    with pytest.raises(HTTPException) as e:
        service.check_pref(key, value)
    assert e.value.status_code == 400
    assert key in e.value.detail or "identity" in e.value.detail


@pytest.mark.parametrize("value", ["left", "Bottom", "", 1, True])
def test_reading_pane_is_one_of_three(value):
    with pytest.raises(HTTPException) as exc:
        service.check_pref("reading_pane", value)
    assert exc.value.status_code == 400
