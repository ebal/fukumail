"""Mail Wrapped: statistics from the local header cache (no mail server round trips
except one folder listing per account to learn which folders are Sent, Junk, ...)."""
import datetime as dt
import json
import re
import time
from collections import Counter

from fastapi import Depends, HTTPException

from fukumail import db
from fukumail.mail import accounts
from fukumail.security import current_user

_roles_cache = {}


def _roles(acc):
    """{folder id: role} for an account, cached for 10 minutes."""
    hit = _roles_cache.get(acc.id)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    try:
        roles = {f["id"]: f.get("role") for f in accounts.backend(acc).folders()}
    except Exception:  # noqa: BLE001 - server unreachable: guess from names
        roles = {}
    _roles_cache[acc.id] = (time.time(), roles)
    return roles


def _guess_role(folder):
    f = folder.lower()
    for role, words in (("sent", ("sent", "απεσταλ", "gesendet", "envoy")), ("drafts", ("draft", "πρόχειρ")),
                        ("junk", ("junk", "spam", "ανεπιθ")), ("trash", ("trash", "deleted", "bin", "κάδος"))):
        if any(w in f for w in words):
            return role
    return None


def period_bounds(period, tz_minutes=0):
    if abs(tz_minutes) > 24 * 60:
        raise HTTPException(400, "tz is the difference to UTC in minutes, such as -120")
    now = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=tz_minutes)
    if period == "12m":
        y, m = now.year, now.month - 11
        if m <= 0:
            y, m = y - 1, m + 12
        start = dt.datetime(y, m, 1, tzinfo=dt.timezone.utc)
        end = now + dt.timedelta(days=1)
        label = "last 12 months"
    else:
        if not re.fullmatch(r"(19|20)[0-9]{2}", period):
            raise HTTPException(400, "period is 12m or a year such as 2026")
        year = int(period)
        start = dt.datetime(year, 1, 1, tzinfo=dt.timezone.utc)
        end = dt.datetime(year + 1, 1, 1, tzinfo=dt.timezone.utc)
        label = str(year)
    off = tz_minutes * 60
    return int(start.timestamp()) + off, int(end.timestamp()) + off, label, start


def stats(user, period="12m", tz_minutes=0):
    accs = accounts.for_user(user.id)
    if not accs:
        raise HTTPException(404, "No mail account")
    start, end, label, start_dt = period_bounds(period, tz_minutes)
    mine = {a.email.lower() for a in accs} | {(i.get("email") or "").lower() for i in user.prefs.get("identities") or []}
    received, sent = [], []
    junk = 0
    for acc in accs:
        roles = _roles(acc)
        rows = db.q("SELECT folder, msgid, from_name, from_addr, to_addrs, date, flags, has_attachments, size "
                    "FROM messages WHERE account_id=? AND date>=? AND date<?", (acc.id, start, end))
        for r in rows:
            role = roles.get(r["folder"]) or _guess_role(r["folder"])
            if role == "drafts" or role == "trash":
                continue
            if role == "junk":
                junk += 1
                continue
            if role == "sent" or (r["from_addr"] or "").lower() in mine:
                sent.append(r)
            else:
                received.append(r)

    def dedupe(rows):
        seen, out = set(), []
        for r in rows:
            if r["msgid"] in seen:
                continue
            seen.add(r["msgid"])
            out.append(r)
        return out
    received, sent = dedupe(received), dedupe(sent)

    def local(ts):
        return dt.datetime.fromtimestamp(ts - tz_minutes * 60, dt.timezone.utc)

    months = []
    cursor = start_dt.replace(day=1)
    for _ in range(12):
        months.append(cursor.strftime("%Y-%m"))
        cursor = (cursor + dt.timedelta(days=32)).replace(day=1)
    by_month_in = Counter(local(r["date"]).strftime("%Y-%m") for r in received)
    by_month_out = Counter(local(r["date"]).strftime("%Y-%m") for r in sent)
    heat = [[0] * 24 for _ in range(7)]
    days = Counter()
    for r in received:
        t = local(r["date"])
        heat[t.weekday()][t.hour] += 1
        days[t.strftime("%Y-%m-%d")] += 1
    senders = Counter()
    names = {}
    for r in received:
        addr = (r["from_addr"] or "").lower()
        if addr:
            senders[addr] += 1
            names.setdefault(addr, r["from_name"] or "")
    domains = Counter(a.rsplit("@", 1)[-1] for a in senders.elements() if "@" in a)
    recipients = Counter()
    rnames = {}
    for r in sent:
        for p in json.loads(r["to_addrs"] or "[]"):
            e = (p.get("email") or "").lower()
            if e and e not in mine:
                recipients[e] += 1
                rnames.setdefault(e, p.get("name") or "")
    hours = Counter()
    for d in range(7):
        for h in range(24):
            hours[h] += heat[d][h]
    weekdays = [sum(heat[d]) for d in range(7)]
    total_in = len(received)
    unread = sum(1 for r in received if "\\Seen" not in (r["flags"] or ""))
    busiest = days.most_common(1)[0] if days else None
    coverage = db.one(f"SELECT COUNT(*) AS n FROM messages WHERE account_id IN ({','.join('?' * len(accs))})",
                      [a.id for a in accs])["n"]
    return {
        "label": label, "period": period,
        "received": total_in, "sent": len(sent), "junk": junk,
        "senders": len(senders), "read_pct": round(100 * (total_in - unread) / total_in) if total_in else 0,
        "attachments": sum(1 for r in received if r["has_attachments"]),
        "bytes": sum(r["size"] or 0 for r in received),
        "weeks": max(1, round((min(end, time.time()) - start) / 604800)),
        "months": [{"month": m, "in": by_month_in.get(m, 0), "out": by_month_out.get(m, 0)} for m in months],
        "top_senders": [{"email": e, "name": names.get(e, ""), "count": c} for e, c in senders.most_common(10)],
        "top_domains": [{"domain": d, "count": c} for d, c in domains.most_common(8)],
        "top_recipients": [{"email": e, "name": rnames.get(e, ""), "count": c} for e, c in recipients.most_common(8)],
        "heatmap": heat, "weekdays": weekdays,
        "peak_hour": hours.most_common(1)[0][0] if total_in else None,
        "busiest_day": {"date": busiest[0], "count": busiest[1]} if busiest else None,
        "cached_messages": coverage,
        "years": [y["y"] for y in db.q(
            f"""SELECT DISTINCT CAST(strftime('%Y', date, 'unixepoch') AS INTEGER) AS y FROM messages
                WHERE account_id IN ({','.join('?' * len(accs))}) AND date > 0 ORDER BY y DESC LIMIT 10""",
            [a.id for a in accs])],
    }


def register(api):
    @api.router.get("/stats")
    def get_stats(period: str = "12m", tz: int = 0, user=Depends(current_user)):
        return stats(user, period, tz)

    @api.mcp_tool("mail_stats",
                  "The user's mail statistics for a year (e.g. '2026') or 'the last 12 months' ('12m'): "
                  "volume per month, top senders, domains and recipients, busiest day and hour.",
                  {"type": "object", "properties": {"period": {"type": "string", "default": "12m"}}}, access="read")
    def mcp_stats(user, args):
        s = stats(user, args.get("period") or "12m")
        s.pop("heatmap", None)
        return s
