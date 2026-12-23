"""Sender trust: SPF/DKIM/DMARC results from the receiving server, plus a best-practice
grade for the sender's domain based on its public DNS records."""
import re
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException

from fukumail import db
from fukumail.mail.parse import read_auth_results

GLOBAL = 0  # plugin storage owner for shared (non-user) data

WEIGHTS = {"spf": 25, "spf_strict": 10, "dmarc": 30, "dkim": 20, "mta_sts": 7, "tls_rpt": 4, "bimi": 4}


def _auth_results(headers, trusted):
    """Pick the Authentication-Results header to believe, and read spf/dkim/dmarc from it."""
    for h in headers:
        authserv = (h.split(";", 1)[0].split() or [""])[0].lower()
        if not trusted or authserv in trusted:
            return read_auth_results(h)
    return None


class NoAnswer(Exception):
    """The DNS didn't answer: that says nothing about the record."""


def _txt(name):
    import dns.exception
    import dns.name
    import dns.resolver

    try:
        answer = dns.resolver.resolve(name, "TXT", lifetime=3)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.name.LabelTooLong, dns.name.EmptyLabel, dns.name.NameTooLong, UnicodeError):
        return []
    except (dns.exception.DNSException, OSError) as exc:
        raise NoAnswer(name) from exc
    out = []
    for rr in answer:
        out.append(b"".join(rr.strings).decode("utf-8", "replace"))
    return out


def _starts(records, prefix):
    for r in records:
        if r.lower().replace(" ", "").startswith(prefix.lower()):
            return r
    return None


def domain_report(domain):
    """The mail records of a domain. The lookups run side by side, so a DNS that doesn't
    answer costs seconds once. Raises NoAnswer then."""
    labels = domain.split(".")
    names = [domain, f"_dmarc.{domain}", "_dmarc." + ".".join(labels[-2:]), f"_mta-sts.{domain}", f"_smtp._tls.{domain}",
             f"default._bimi.{domain}"]
    with ThreadPoolExecutor(max_workers=len(names), thread_name_prefix="sender-trust") as pool:
        base, dmarc, org_dmarc, mta_sts, tls_rpt, bimi = pool.map(_txt, names)
    rep = {"domain": domain, "checked_at": int(time.time())}
    spf = _starts(base, "v=spf1")
    rep["spf_record"] = spf
    m = re.search(r"([-~?+])all\b", spf or "")
    rep["spf_all"] = m.group(1) + "all" if m else None
    rep["dmarc_record"] = _starts(dmarc, "v=DMARC1") or _starts(org_dmarc, "v=DMARC1")
    p = re.search(r"\bp=(\w+)", rep["dmarc_record"] or "", re.I)
    rep["dmarc_policy"] = p.group(1).lower() if p else None
    rep["mta_sts"] = bool(_starts(mta_sts, "v=STSv1"))
    rep["tls_rpt"] = bool(_starts(tls_rpt, "v=TLSRPTv1"))
    rep["bimi"] = bool(_starts(bimi, "v=BIMI1"))
    return rep


def _grade(score):
    for limit, letter in ((85, "A"), (70, "B"), (55, "C"), (40, "D")):
        if score >= limit:
            return letter
    return "F"


def score_report(rep, dkim_ok):
    checks = [
        {"id": "spf", "label": "SPF record published", "ok": bool(rep.get("spf_record")), "points": WEIGHTS["spf"]},
        {"id": "spf_strict", "label": "SPF ends in -all (strict)", "ok": rep.get("spf_all") == "-all",
         "partial": rep.get("spf_all") == "~all", "points": WEIGHTS["spf_strict"]},
        {"id": "dmarc", "label": "DMARC policy enforced (quarantine or reject)",
         "ok": rep.get("dmarc_policy") in ("reject", "quarantine"),
         "partial": rep.get("dmarc_policy") == "none", "points": WEIGHTS["dmarc"]},
        {"id": "dkim", "label": "DKIM key published for the signature", "ok": bool(dkim_ok), "points": WEIGHTS["dkim"]},
        {"id": "mta_sts", "label": "MTA-STS (enforced TLS for incoming mail)", "ok": rep.get("mta_sts"),
         "points": WEIGHTS["mta_sts"]},
        {"id": "tls_rpt", "label": "TLS reporting", "ok": rep.get("tls_rpt"), "points": WEIGHTS["tls_rpt"]},
        {"id": "bimi", "label": "BIMI brand logo", "ok": rep.get("bimi"), "points": WEIGHTS["bimi"]},
    ]
    score = 0
    for c in checks:
        if c["ok"]:
            score += c["points"]
        elif c.get("partial"):
            score += c["points"] // 2 if c["id"] == "spf_strict" else c["points"] // 4
    return score, _grade(score), checks


AUTH_POINTS = {"spf": 30, "dkim": 30, "dmarc": 40}


def auth_score(auth):
    """0-100 for how well this message proved where it came from (None = nothing to go on)."""
    if not any(k in auth for k in AUTH_POINTS):
        return None
    score = 0
    for k, pts in AUTH_POINTS.items():
        r = auth.get(k)
        if r == "pass":
            score += pts
        elif r in ("neutral", "softfail", "bestguesspass") and k == "spf":
            score += pts // 3
    return score


def level(score):
    """a (great) .. e (bad): the colour step shown in the browser."""
    if score is None:
        return "none"
    for limit, name in ((90, "a"), (75, "b"), (55, "c"), (35, "d")):
        if score >= limit:
            return name
    return "e"


def register(api):
    def read_auth(parsed):
        """SPF, DKIM and DMARC as the receiving server found them ({} when it didn't say),
        from the Authentication-Results header of a server the administrator trusts."""
        trusted = [t.lower() for t in api.settings.get("trusted_authserv") or []]
        auth = _auth_results(parsed.get("auth_results") or [], trusted) or {}
        if "spf" not in auth and parsed.get("received_spf"):
            auth["spf"] = (parsed["received_spf"][0].split() or ["none"])[0].lower()
        return auth

    api.export(auth=read_auth)              # for other plugins (junk-stats)

    silent = {}         # domain → when its DNS last didn't answer: not asked again for a while

    def forget_old():
        """Grades nobody asked for lately go, so the cache doesn't grow with every sender."""
        db.run("""DELETE FROM plugin_data WHERE plugin='sender-trust' AND user_id=? AND (key LIKE 'domain:%' OR key LIKE 'dkim:%')
                  AND COALESCE(json_extract(value, '$.checked_at'), json_extract(value, '$.t'), 0) < ?""",
               (GLOBAL, int(time.time()) - 30 * 86400))

    def cached_domain(domain):
        store = api.storage(GLOBAL)
        key = f"domain:{domain}"
        hit = store.get(key)
        ttl = float(api.settings.get("cache_hours") or 24) * 3600
        if hit and time.time() - hit.get("checked_at", 0) < ttl:
            return hit
        if time.time() - silent.get(domain, 0) < 600:
            raise NoAnswer(domain)
        try:
            rep = domain_report(domain)
        except NoAnswer:
            if len(silent) > 1000:
                silent.clear()
            silent[domain] = time.time()
            raise
        store.set(key, rep)
        forget_old()
        return rep

    def cached_dkim(selector, domain):
        store = api.storage(GLOBAL)
        key = f"dkim:{selector}._domainkey.{domain}"
        hit = store.get(key)
        if hit and time.time() - hit["t"] < 86400:
            return hit["ok"]
        if time.time() - silent.get(key, 0) < 600:
            raise NoAnswer(domain)
        try:
            ok = bool(_txt(f"{selector}._domainkey.{domain}"))
        except NoAnswer:
            silent[key] = time.time()
            raise
        store.set(key, {"ok": ok, "t": time.time()})
        return ok

    @api.hook("message_view")
    def view(ctx, parsed, msg):
        auth = read_auth(parsed)
        score = auth_score(auth)
        out = {"auth": auth, "auth_score": score, "auth_level": level(score)}
        sender = (parsed.get("from") or {}).get("email", "")
        domain = sender.rsplit("@", 1)[-1].lower() if "@" in sender else ""
        if domain and api.settings.get("dns_checks", True):
            try:
                out["domain"] = grade_sender(domain, parsed)
            except NoAnswer:
                out["dns_silent"] = True
        return out

    def grade_sender(domain, parsed):
        rep = cached_domain(domain)
        sigs = [s for s in parsed.get("dkim_signatures") or [] if s.get("s")]
        aligned = [s for s in sigs if s["d"] == domain or domain.endswith("." + s["d"]) or s["d"].endswith("." + domain)]
        dkim_ok = any(cached_dkim(s["s"], s["d"]) for s in (aligned or sigs)[:2])
        score, grade, checks = score_report(rep, dkim_ok)
        return {"name": domain, "score": score, "grade": grade, "checks": checks, "level": level(score),
                "dmarc_policy": rep.get("dmarc_policy"), "spf_all": rep.get("spf_all")}

    @api.mcp_tool("check_sender_domain", "Grade a sending domain's email set-up (SPF, DMARC, DKIM, MTA-STS, "
                  "TLS-RPT, BIMI) from A to F.",
                  {"type": "object", "properties": {"domain": {"type": "string"},
                                                    "dkim_selector": {"type": "string"}}, "required": ["domain"]}, access="read")
    def check(user, args):
        domain, selector = str(args.get("domain") or "").lower().strip(), str(args.get("dkim_selector") or "").strip()
        if not re.fullmatch(r"(?=.{3,253}$)[^\s.@/]{1,63}(\.[^\s.@/]{1,63})+", domain):
            raise HTTPException(400, "domain should look like example.com")
        try:
            rep = cached_domain(domain)
            dkim_ok = cached_dkim(selector, domain) if selector else False
        except NoAnswer as exc:
            raise HTTPException(502, f"The DNS for {domain} doesn't answer right now. Try again in a few minutes") from exc
        score, grade, checks = score_report(rep, dkim_ok)
        return {"domain": domain, "grade": grade, "score": score, "level": level(score), "checks": checks,
                "spf_record": rep.get("spf_record"), "dmarc_record": rep.get("dmarc_record")}
