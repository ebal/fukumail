"""Mail Wrapped: which mail counts as received, sent or junk, the period and time zone, and
the totals a year of known mail adds up to."""
import calendar
import datetime as dt
import json
import types

import pytest
from conftest import endpoint, load_plugin, registered
from fastapi import HTTPException

from fukumail import db

mw = load_plugin("mail-wrapped")
USER = types.SimpleNamespace(id=1, email="me@example.com", prefs={"identities": [{"email": "Alias@Example.com"}]})


@pytest.fixture
def fresh(empty_db, monkeypatch):
    monkeypatch.setattr(mw, "_roles_cache", {})
    db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (1, 'me@example.com', '', '{}')")
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES (5, 1, 'me@example.com', 'me', 'imap', '{}', '{}', x'00')""")


def server(monkeypatch, folders=None):
    """The account's folder listing; None: the server can't be reached. Returns the calls."""
    calls = []

    class Backend:
        def folders(self):
            calls.append(1)
            if folders is None:
                raise OSError("unreachable")
            return folders
    monkeypatch.setattr(mw.accounts, "backend", lambda acc: Backend())
    return calls


def ts(*when):
    return calendar.timegm(dt.datetime(*when).timetuple())


def put(folder, msgid, when, sender="ann@example.org", name="Ann", to=(), flags="", attachments=0, size=0):
    uid = db.one("SELECT COUNT(*) n FROM messages")["n"] + 1
    db.run("""INSERT INTO messages(account_id, folder, uid, msgid, subject, from_name, from_addr, to_addrs, date,
                                   flags, has_attachments, size, thread)
              VALUES (5, ?, ?, ?, 's', ?, ?, ?, ?, ?, ?, ?, '')""",
           (folder, uid, msgid, name, sender, json.dumps([{"email": e, "name": n} for e, n in to]), ts(*when),
            flags, attachments, size))


def a_year(monkeypatch):
    server(monkeypatch, [{"id": "INBOX", "role": "inbox"}, {"id": "Sent Items", "role": "sent"}])
    put("INBOX", "<a1>", (2024, 3, 4, 9, 10), flags="\\Seen", attachments=1, size=100)   # a Monday
    put("Archive", "<a1>", (2024, 3, 4, 9, 10), flags="\\Seen", attachments=1, size=100)  # the same, copied
    put("INBOX", "<a2>", (2024, 3, 4, 9, 40), size=50)
    put("INBOX", "<b1>", (2024, 7, 3, 18, 0), sender="Deals@Shop.example", name="Shop")   # a Wednesday
    put("INBOX", "<s1>", (2024, 3, 5, 8, 0), sender="alias@example.com", to=[("carol@example.net", "Carol"),
                                                                              ("me@example.com", "Me")])
    put("Sent Items", "<s2>", (2024, 7, 4, 8, 0), sender="other@example.com", to=[("carol@example.net", "")])
    put("Spam", "<j1>", (2024, 5, 1, 0, 0))
    put("Drafts", "<d1>", (2024, 5, 1, 0, 0))
    put("Trash", "<t1>", (2024, 5, 1, 0, 0))
    put("INBOX", "<old>", (2023, 6, 1, 0, 0))


def test_a_year_of_mail(fresh, monkeypatch):
    a_year(monkeypatch)
    s = mw.stats(USER, "2024")
    assert (s["label"], s["received"], s["sent"], s["junk"], s["senders"]) == ("2024", 3, 2, 1, 2)
    assert (s["read_pct"], s["attachments"], s["bytes"], s["weeks"]) == (33, 1, 150, 52)
    assert [m["month"] for m in s["months"]][::11] == ["2024-01", "2024-12"]
    assert {m["month"]: (m["in"], m["out"]) for m in s["months"] if m["in"] or m["out"]} == {
        "2024-03": (2, 1), "2024-07": (1, 1)}
    assert s["top_senders"] == [{"email": "ann@example.org", "name": "Ann", "count": 2},
                                {"email": "deals@shop.example", "name": "Shop", "count": 1}]
    assert s["top_domains"] == [{"domain": "example.org", "count": 2}, {"domain": "shop.example", "count": 1}]
    assert s["top_recipients"] == [{"email": "carol@example.net", "name": "Carol", "count": 2}]   # never yourself
    assert s["heatmap"][0][9] == 2 and s["weekdays"] == [2, 0, 1, 0, 0, 0, 0]
    assert s["peak_hour"] == 9 and s["busiest_day"] == {"date": "2024-03-04", "count": 2}
    assert s["cached_messages"] == 10 and s["years"] == [2024, 2023]


def test_an_empty_year(fresh, monkeypatch):
    server(monkeypatch, [])
    s = mw.stats(USER, "2020")
    assert (s["received"], s["read_pct"], s["peak_hour"], s["busiest_day"], s["years"]) == (0, 0, None, None, [])


def test_the_time_zone_moves_the_year_boundary(fresh, monkeypatch):
    server(monkeypatch, [])
    put("INBOX", "<n1>", (2023, 12, 31, 23, 30))          # 00:30 on New Year's Day in UTC+1
    assert mw.stats(USER, "2024")["received"] == 0
    s = mw.stats(USER, "2024", tz_minutes=-60)
    assert s["received"] == 1 and s["months"][0] == {"month": "2024-01", "in": 1, "out": 0}


def test_folder_roles_come_from_the_server_once(fresh, monkeypatch):
    calls = server(monkeypatch, [{"id": "Boîte", "role": "junk"}])
    put("Boîte", "<j1>", (2024, 1, 2))
    assert mw.stats(USER, "2024")["junk"] == 1
    mw.stats(USER, "2024")
    assert calls == [1]                                    # the second time from the cache


def test_folder_roles_are_guessed_when_the_server_is_away(fresh, monkeypatch):
    calls = server(monkeypatch, None)
    put("INBOX.Απεσταλμένα", "<s1>", (2024, 1, 2), sender="ann@example.org")
    put("Junk E-mail", "<j1>", (2024, 1, 2))
    s = mw.stats(USER, "2024")
    assert (s["received"], s["sent"], s["junk"]) == (0, 1, 1) and calls == [1]


@pytest.mark.parametrize("folder, role", [
    ("Sent", "sent"), ("Gesendete Objekte", "sent"), ("Éléments envoyés", "sent"), ("Πρόχειρα", "drafts"),
    ("[Gmail]/Spam", "junk"), ("Deleted Items", "trash"), ("Κάδος", "trash"), ("INBOX", None), ("Receipts", None),
])
def test_guess_role(folder, role):
    assert mw._guess_role(folder) == role


def frozen(monkeypatch, *when):
    class Fixed(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(*when, tzinfo=dt.timezone.utc)
    monkeypatch.setattr(mw, "dt", types.SimpleNamespace(datetime=Fixed, timedelta=dt.timedelta, timezone=dt.timezone))


@pytest.mark.parametrize("today, first", [((2026, 3, 15), (2025, 4, 1)), ((2026, 12, 21), (2026, 1, 1))])
def test_the_last_12_months(monkeypatch, today, first):
    frozen(monkeypatch, *today)
    start, end, label, start_dt = mw.period_bounds("12m")
    assert label == "last 12 months" and (start_dt.year, start_dt.month, start_dt.day) == first
    assert start == ts(*first) and end == ts(*today) + 86400


def test_no_account(fresh):
    with pytest.raises(HTTPException) as e:
        mw.stats(types.SimpleNamespace(id=9, prefs={}))
    assert e.value.status_code == 404


def test_route_and_tool(fresh, monkeypatch):
    a_year(monkeypatch)
    m, api = registered("mail-wrapped", mw)
    assert endpoint(api, "/stats")(period="2024", tz=0, user=USER)["received"] == 3
    tool = m.mcp_tools["mail_stats"]
    assert tool["access"] == "read"
    out = tool["fn"](USER, {"period": "2024"})
    assert out["received"] == 3 and "heatmap" not in out


@pytest.mark.parametrize("period,tz", [("0", 0), ("9999", 0), ("99999", 0), ("²", 0), ("", 0), ("nonsense", 0), ("2026", 10**12), ("12m", -10**12)])
def test_a_period_that_is_none_is_refused(period, tz):
    with pytest.raises(HTTPException) as err:
        mw.period_bounds(period, tz)
    assert err.value.status_code == 400


def test_periods():
    start, end, label, _ = mw.period_bounds("2026", -120)
    assert label == "2026" and end - start == 365 * 86400
    assert mw.period_bounds("12m", 600)[2] == "last 12 months"
