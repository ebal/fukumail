"""Demo data for the README screenshots (scripts/screenshots.sh): a believable mailbox,
calendars, contacts, feeds, filters and tags, all fictional, in the end-to-end stack.

Runs on the stack's network, like seed.py: python /e2e/demo.py
Every person, company and address here is made up; domains end in .example (RFC 2606).
"""
import datetime as dt
import http.cookiejar
import imaplib
import json
import math
import struct
import sys
import time
import urllib.error
import urllib.request
import zlib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parsedate_to_datetime

sys.path.insert(0, '/e2e')
from seed import connect, tiny_docx, tiny_pdf, tiny_xlsx  # noqa: E402

BASE = 'http://fukumail:8780'
ME = 'me@example.com'
NOW = time.time()
HOUR, DAY = 3600, 86400
TZ = 'Europe/Athens'


# --- pictures ------------------------------------------------------------------------

def png(w, h, pixel):
    """A PNG from pixel(x, y) -> (r, g, b)."""
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = b''.join(b'\x00' + b''.join(bytes(pixel(x, y)) for x in range(w)) for y in range(h))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(rows, 9)) + chunk(b'IEND', b''))


def mix(a, b, t):
    t = min(1.0, max(0.0, t))
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def landscape(w=960, h=600, seed=0.0):
    """Sky, two ranges of hills and a lake: a holiday photo, drawn."""
    def pixel(x, y):
        far = h * .52 + math.sin(x / 110 + seed) * 36 + math.sin(x / 34 + seed * 2) * 10
        near = h * .68 + math.sin(x / 160 + seed * 3) * 44
        if y > h * .84:
            return mix((120, 170, 200), (70, 120, 160), (y - h * .84) / (h * .16))
        if y > near:
            return mix((92, 140, 92), (60, 104, 70), (y - near) / h * 3)
        if y > far:
            return mix((150, 160, 190), (118, 132, 170), (y - far) / h * 4)
        return mix((250, 214, 180), (150, 190, 230), 1 - y / (h * .55))
    return png(w, h, pixel)


def chart(w=420, h=240):
    """A bar chart for the quarterly report."""
    bars = [.35, .5, .45, .7, .62, .86]
    def pixel(x, y):
        i, r = divmod(x - 30, 62)
        if 0 <= i < len(bars) and 8 < r < 52 and y > h - 20 - bars[i] * (h - 40):
            return (124, 106, 206) if i == len(bars) - 1 else (183, 170, 235)
        return (235, 235, 242) if y == h - 20 or (y % 40 == 0) else (252, 251, 255)
    return png(w, h, pixel)


# --- mail ------------------------------------------------------------------------------

msgs = []


def mk(frm, subj, body, ago, to=ME, html=None, headers=None, attach=(), mid=None):
    m = EmailMessage()
    m['From'], m['To'], m['Subject'] = frm, to, subj
    m['Date'] = formatdate(NOW - ago, localtime=False)
    m['Message-ID'] = mid or make_msgid(domain='mail.example')
    for k, v in (headers or {}).items():
        m[k] = v
    m.set_content(body)
    if html:
        m.add_alternative(html, subtype='html')
    for name, maintype, subtype, data in attach:
        m.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    msgs.append(m)
    return m['Message-ID']


PASS = {'Authentication-Results': 'mx.example.com; spf=pass smtp.mailfrom={d}; dkim=pass header.d={d}; dmarc=pass header.from={d}'}


def auth(domain):
    return {k: v.format(d=domain) for k, v in PASS.items()}


# A conversation: Iris, my reply (moved to Sent later), Iris again.
g1 = mk('Iris Mendel <iris@greenhouse.example>', 'Garden plans for spring',
        "Hi Sam,\n\nI sketched the beds for spring. Tomatoes along the south fence, beans on the arch, "
        "and the herbs by the kitchen door where we'll actually use them.\n\nCan we meet on Thursday to pick seeds?\n\nIris",
        ago=DAY * 2 + HOUR * 3, headers=auth('greenhouse.example'))
g2 = mk('Sam Rivera <me@example.com>', 'Re: Garden plans for spring',
        "Love it. Thursday works, lunch at 12:30?\n\nI'll bring the seed catalogue.\n\nOn Monday, Iris wrote:\n"
        "> Can we meet on Thursday to pick seeds?", ago=DAY + HOUR * 5, to='Iris Mendel <iris@greenhouse.example>',
        headers={'In-Reply-To': g1, 'References': g1})
mk('Iris Mendel <iris@greenhouse.example>', 'Re: Garden plans for spring',
   "Perfect, 12:30 it is. I found heirloom tomato seeds at the market, the yellow pear ones.\n\n"
   "> Love it. Thursday works, lunch at 12:30?\n>> Can we meet on Thursday to pick seeds?\n\nIris",
   ago=HOUR * 1 - 600, headers={'In-Reply-To': g2, 'References': f'{g1} {g2}', **auth('greenhouse.example')})

# A meeting invitation (the calendar plugin offers "Add to calendar").
today = dt.date.today()
friday = today + dt.timedelta(days=(4 - today.weekday()) % 7)
ics = "\r\n".join([
    "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Demo//EN", "METHOD:REQUEST", "BEGIN:VEVENT",
    "UID:retro-demo@studio.example", f"DTSTAMP:{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}",
    f"DTSTART;TZID={TZ}:{friday:%Y%m%d}T150000", f"DTEND;TZID={TZ}:{friday:%Y%m%d}T160000",
    "SUMMARY:Team retro", "LOCATION:Studio, room 2", "ORGANIZER;CN=Noor Haddad:mailto:noor@studio.example",
    f"ATTENDEE;CN=Sam Rivera;RSVP=TRUE:mailto:{ME}", "END:VEVENT", "END:VCALENDAR", ""])
mk('Noor Haddad <noor@studio.example>', 'Invitation: Team retro on Friday',
   "Hi team,\n\nLet's look back at the release on Friday afternoon: what went well, what we'd change.\n"
   "Bring one thing each.\n\nNoor", ago=HOUR * 2 + 900, headers=auth('studio.example'),
   attach=[('invite.ics', 'text', 'calendar', ics.encode())])

# Attachments: PDF, chart, Word and Excel (attachment preview shows each).
mk('Jonas Berg <jonas@northwind.example>', 'Q4 report and budget',
   "Hi Sam,\n\nAttached: the Q4 report, the chart for the board and the budget sheet. "
   "The minutes from Tuesday are in the Word file.\n\nThe short version: we're 12% ahead of plan.\n\nJonas",
   ago=HOUR * 4, headers=auth('northwind.example'),
   attach=[('q4-report.pdf', 'application', 'pdf', tiny_pdf(['Q4 report', 'Revenue up 12%', 'Next steps'])),
           ('growth-chart.png', 'image', 'png', chart()),
           ('minutes.docx', 'application', 'vnd.openxmlformats-officedocument.wordprocessingml.document', tiny_docx()),
           ('budget.xlsx', 'application', 'vnd.openxmlformats-officedocument.spreadsheetml.sheet', tiny_xlsx())])

# A canary for the browser checks: a script tag, an inline handler and a javascript: iframe
# in the HTML. If any of it runs, the browser test fails.
mk('Mallory <mallory@evil.example>', 'Canary: scripts stay scripts',
   "This message carries a script tag and an image with an inline handler. None of it runs.",
   ago=HOUR * 3, headers=auth('evil.example'),
   html='<p>Ordinary text.</p><script>window.__canary = (window.__canary || 0) + 1;</script>'
        '<img src="https://nowhere.invalid/x.png" onerror="window.__canary = (window.__canary || 0) + 100">'
        '<iframe src="javascript:window.__canary = 999"></iframe>')

# A newsletter with trackers and List-Unsubscribe (tracker blocker, unsubscribe).
mk('The Weekly Loaf <hello@weeklyloaf.example>', 'This week: the 3-day sourdough',
   'Day one, feed the starter. Day two, mix and fold. Day three, bake.', ago=HOUR * 6,
   html='<html><body style="margin:0;background:#fbf6ee"><div style="max-width:560px;margin:auto;padding:28px;font-family:Georgia,serif;color:#3b2f25">'
        '<p style="letter-spacing:.2em;font-size:12px;color:#a0714f">THE WEEKLY LOAF · ISSUE 48</p>'
        '<h1 style="font-weight:normal;font-size:30px;margin:.2em 0">The 3-day sourdough</h1>'
        '<p style="font-size:17px;line-height:1.6">Day one, feed the starter. Day two, mix and fold. Day three, bake '
        'and try very hard to wait an hour before you cut it.</p>'
        '<p><a href="https://weeklyloaf.example/r/3-day?utm_source=newsletter" style="background:#a0714f;color:#fff;'
        'padding:10px 18px;border-radius:20px;text-decoration:none">Read the recipe</a></p>'
        '<img src="https://weeklyloaf.example/hero.jpg" width="500" height="260" alt="A loaf on a board">'
        '<img src="https://t.sendgrid.net/wf/open?upn=demo0000000000000000000000000000" width="1" height="1">'
        '<img src="https://weeklyloaf.list-manage.com/track/open.php?u=demo&id=48" width="1" height="1">'
        '</div></body></html>',
   headers={'List-Unsubscribe': '<mailto:leave@weeklyloaf.example>, <https://weeklyloaf.example/unsubscribe?u=demo>',
            'List-Unsubscribe-Post': 'List-Unsubscribe=One-Click', 'List-Id': 'The Weekly Loaf <news.weeklyloaf.example>',
            **auth('weeklyloaf.example')})

# Older newsletters for the Trackers page (archived below, so the Inbox looks the same):
# made-up senders whose pixels load from real tracking services.
TRACKED = (('Trail Gear Co. <news@trailgear.example>', 'Trail Gear', 'https://trailgear.list-manage.com/track/open.php?u=d&id={n}', 9),
           ('Daily Brief <brief@dailybrief.example>', 'Daily Brief', 'https://t.hubspotemail.net/e1t/to/demo{n}', 8),
           ('Bloom Plants <hello@bloomplants.example>', 'Bloom Plants', 'https://bloomplants.klclick.com/o/demo{n}', 5),
           ('Cinema Club <club@cinemaclub.example>', 'Cinema Club', 'https://t.sendgrid.net/wf/open?upn=demo{n}', 4),
           ('Local Market <deals@localmarket.example>', 'Local Market', '', 4))
for frm, name, pixel, count in TRACKED:
    for n in range(count):
        img = f'<img src="{pixel.format(n=n)}" width="1" height="1">' if pixel and n % 4 != 3 else ''
        mk(frm, f'{name}: issue {40 + n}', f'News from {name}.', ago=DAY * (9 + n * 17 + len(name)),
           html=f'<p>News from {name}. <a href="https://{name.lower().replace(" ", "")}.example/r?utm_source=mail&utm_campaign={n}">Read more</a></p>{img}',
           headers={'List-Unsubscribe': f'<mailto:leave@{frm.split("@")[1].rstrip(">")}>', **auth(frm.split('@')[1].rstrip('>'))})

# Phishing: a look-alike domain and a link that says one site and opens another.
mk('PayPal Service <service@paypa1-support.example>', 'Your account is limited',
   'Please confirm your details.', ago=HOUR * 9,
   html='<div style="font-family:Arial,sans-serif;font-size:15px"><p>Dear customer,</p>'
        '<p>We noticed unusual activity. Your account is <b>limited</b> until you confirm your details.</p>'
        '<p><a href="https://login.account-check.example/x">https://www.paypal.com/signin</a></p>'
        '<p>If you do not confirm within 24 hours your account will be closed.</p></div>',
   headers={'Reply-To': 'paypal.help.desk@gmail.com',
            'Authentication-Results': 'mx.example.com; spf=fail smtp.mailfrom=paypa1-support.example; dkim=none; dmarc=fail'})

# Pictures from a weekend.
mk('Lena Fischer <lena@bergsteigen.example>', "Photos from Sunday's hike",
   "Three from the ridge, the rest are coming. The lake was freezing, Tomás still went in.\n\nLena",
   ago=DAY + HOUR * 2, headers=auth('bergsteigen.example'),
   attach=[('ridge.png', 'image', 'png', landscape(seed=0.3)), ('lake.png', 'image', 'png', landscape(seed=2.1)),
           ('summit.png', 'image', 'png', landscape(seed=4.4))])

mk('Halfway Travel <bookings@halfway.example>', 'Your trip to Lisbon is confirmed', 'Booking HW-58213 is confirmed.', ago=DAY + HOUR * 8,
   html='<div style="font-family:Helvetica,Arial,sans-serif;max-width:520px;border:1px solid #e3e3e3;border-radius:12px;overflow:hidden">'
        '<div style="background:#1f6f78;color:#fff;padding:18px 22px;font-size:20px">Lisbon · 3 nights</div>'
        '<div style="padding:18px 22px;font-size:15px;line-height:1.7">Booking <b>HW-58213</b><br>'
        'Check-in: Monday, 3 pm<br>Check-out: Thursday, 11 am<br>Casa do Azulejo, Rua das Flores 12</div></div>',
   headers=auth('halfway.example'))

mk('Pixel & Pine <accounts@pixelpine.example>', 'Invoice INV-2041', "Hello,\n\nYour invoice for November is attached. Thank you!\n\nPixel & Pine",
   ago=DAY * 2 + HOUR * 6, headers=auth('pixelpine.example'),
   attach=[('INV-2041.pdf', 'application', 'pdf', tiny_pdf(['Invoice INV-2041', 'Total: 480.00 EUR']))])

mk('Tomás Rivera <tomas@example.net>', 'Book club: next pick?',
   "Three candidates for January:\n\n1. A novel about a lighthouse keeper\n2. The one about the mapmakers\n3. Something short, "
   "for once\n\nVote by Sunday!", ago=DAY * 3)
mk('Forge <noreply@forge.example>', '[fukumail] Pull request #142 merged: work week view',
   "Pull request #142 was merged into main.\n\n  feat(dav): add a work week view\n\n3 files changed.", ago=DAY * 3 + HOUR * 4,
   headers={'List-Id': 'fukumail <fukumail.forge.example>'})
mk('Elena Petrova <elena@conf.example>', 'Re: Conference talk draft',
   "This is much better. Cut slide 7 and you're under 20 minutes.\n\n"
   "> I reworked the middle part and moved the demo earlier.\n>> The middle drags a bit, and the demo comes too late.\n"
   ">>> Here's my first draft, be honest!\n\nElena", ago=DAY * 4)
mk('Mara Okafor <mara@example.org>', 'Coffee next week?', "Back in town from Monday. Coffee at the usual place?\n\nMara", ago=DAY * 4 + HOUR * 6)
mk('City Library <holds@library.example>', 'Your holds are ready', "2 items are ready for pickup until Saturday.", ago=DAY * 5)
mk('Kenji Sato <kenji@runclub.example>', 'Running club: winter schedule',
   "We move to 7:30 on Saturdays from next week. Same route, more coffee after.\n\nKenji", ago=DAY * 6)
mk('Bright Energy <billing@brightenergy.example>', 'Your bill for November', "Your November bill is ready: 64.20 EUR, due on the 20th.",
   ago=DAY * 6 + HOUR * 3, headers=auth('brightenergy.example'))
mk('Μαρία Παπαδοπούλου <maria@example.gr>', 'Καλημέρα από την Αθήνα',
   "Καλημέρα! Σου στέλνω το πρόγραμμα για το συνέδριο. Τα λέμε την Πέμπτη.\n\nΜαρία", ago=DAY * 7)
mk('Community Garden <hello@communitygarden.example>', 'Welcome to plot 14!', "Your plot is ready. The water is on from March.",
   ago=DAY * 9, headers={'List-Id': 'Community garden <members.communitygarden.example>'})
mk('Northwind HR <hr@northwind.example>', 'Holiday calendar 2027', "The office is closed from 24 December to 1 January.", ago=DAY * 10)
mk('Jonas Berg <jonas@northwind.example>', 'Offsite agenda', "Draft agenda for the offsite is in the shared folder.", ago=DAY * 12)
mk('Iris Mendel <iris@greenhouse.example>', 'Seed swap on Saturday', "Bring anything you saved this year!", ago=DAY * 14)
mk('Pixel & Pine <accounts@pixelpine.example>', 'Invoice INV-1987', "Your invoice for October is attached.", ago=DAY * 32,
   attach=[('INV-1987.pdf', 'application', 'pdf', tiny_pdf(['Invoice INV-1987', 'Total: 480.00 EUR']))])


# --- API ---------------------------------------------------------------------------------

opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(method, path, body=None):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={'Content-Type': 'application/json', 'X-FukuMail': '1'})
    try:
        with opener.open(req, timeout=60) as r:
            return json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        raise SystemExit(f'demo: {method} {path} -> {e.code} {e.read()[:300]!r}') from e


def form(path, message):
    b = 'demoBoundary'
    data = f'--{b}\r\nContent-Disposition: form-data; name="message"\r\n\r\n{json.dumps(message)}\r\n--{b}--\r\n'.encode()
    req = urllib.request.Request(BASE + path, data=data, method='POST',
                                 headers={'Content-Type': f'multipart/form-data; boundary={b}', 'X-FukuMail': '1'})
    with opener.open(req, timeout=60) as r:
        return json.loads(r.read())


def inbox():
    return call('GET', f'/api/messages?account={acc}&folder=INBOX&limit=100')['items']


def uids(folder_items, *subjects, sender=None):
    return [m['uid'] for m in folder_items if m['subject'] in subjects and (not sender or sender in (m.get('from') or {}).get('email', ''))]


# Oldest first: the list follows the order the server received them in.
msgs.sort(key=lambda m: parsedate_to_datetime(m['Date']))
s = connect()
for m in msgs:
    s.send_message(m, to_addrs=[ME])
s.quit()

call('POST', '/api/login', {'email': ME, 'password': 'pw'})
acc = call('GET', '/api/folders')['accounts'][0]['id']
for _ in range(60):
    if len(inbox()) >= len(msgs):
        break
    call('POST', '/api/sync/run', {})
    time.sleep(1)
else:
    raise SystemExit(f'demo: only {len(inbox())} of {len(msgs)} messages arrived')

# Who I am.
call('PUT', '/api/me/prefs', {
    'identities': [{'id': 'me', 'name': 'Sam Rivera', 'email': ME, 'default': True, 'signature': 'sig'}],
    'signatures': [{'id': 'sig', 'name': 'Personal', 'text': 'Sam'}],
    'time_format': '24'})

# Folders: the usual ones, plus a few of my own.
for name, parent in (('Sent', None), ('Drafts', None), ('Archive', None), ('Junk', None), ('Trash', None),
                     ('Projects', None), ('Garden', 'Projects'), ('Website', 'Projects'), ('Receipts', None), ('Travel', None)):
    call('POST', '/api/folders', {'account': acc, 'name': name, **({'parent': parent} if parent else {})})
folders = call('GET', '/api/folders')['accounts'][0]['folders']
path = {f['id'].split(f.get('delim') or '/')[-1]: f['id'] for f in folders}
call('PUT', '/api/me/prefs', {'folder_actions': {str(acc): {'archive': path['Archive']}}})

items = inbox()
mine = [m['uid'] for m in items if (m.get('from') or {}).get('email') == ME]
call('POST', '/api/messages/move', {'account': acc, 'folder': 'INBOX', 'uids': mine, 'dest': path['Sent']})
items = inbox()
call('POST', '/api/messages/move', {'account': acc, 'folder': 'INBOX', 'dest': path['Receipts'],
                                    'uids': uids(items, 'Invoice INV-1987')})
call('POST', '/api/messages/move', {'account': acc, 'folder': 'INBOX', 'dest': path['Archive'],
                                    'uids': uids(items, 'Offsite agenda', 'Holiday calendar 2027', 'Seed swap on Saturday')})
call('POST', '/api/messages/move', {'account': acc, 'folder': 'INBOX', 'dest': path['Garden'],
                                    'uids': uids(items, 'Welcome to plot 14!')})
call('POST', '/api/messages/move', {'account': acc, 'folder': 'INBOX', 'dest': path['Archive'], 'uids': [
    m['uid'] for m in items if any((m.get('from') or {}).get('email', '') == t[0].split('<')[1].rstrip('>') for t in TRACKED)]})
items = inbox()

# Read and unread, flags.
unread = ('Garden plans for spring', 'Re: Garden plans for spring', 'Invitation: Team retro on Friday', 'Q4 report and budget',
          'This week: the 3-day sourdough', 'Your account is limited')
call('POST', '/api/messages/flags', {'account': acc, 'folder': 'INBOX', 'add': ['\\Seen'],
                                     'uids': [m['uid'] for m in items if m['subject'] not in unread]})
call('POST', '/api/messages/flags', {'account': acc, 'folder': 'INBOX', 'add': ['\\Flagged'],
                                     'uids': uids(items, 'Q4 report and budget', 'Book club: next pick?')})

# Tags.
for name, colour in (('Work', 4), ('Family', 1), ('Travel', 5), ('Garden', 3), ('Receipts', 6)):
    call('POST', '/api/tags', {'name': name, 'color': colour})
for tag, subjects in (('Work', ('Q4 report and budget', 'Invitation: Team retro on Friday', 'Re: Conference talk draft')),
                      ('Garden', ('Garden plans for spring', 'Re: Garden plans for spring')),
                      ('Travel', ("Your trip to Lisbon is confirmed", "Photos from Sunday's hike")),
                      ('Receipts', ('Invoice INV-2041', 'Your bill for November')),
                      ('Family', ('Book club: next pick?',))):
    call('POST', '/api/messages/tags', {'account': acc, 'folder': 'INBOX', 'uids': uids(items, *subjects), 'add': [tag]})

# Filters and an (inactive) vacation reply, on the ManageSieve server.
call('PUT', '/api/plugins/sieve/state', {
    'rules': [{'id': 'news', 'name': 'Newsletters to Reading', 'conditions': [{'field': 'list_id', 'op': 'contains', 'value': 'weeklyloaf'}],
               'actions': [{'type': 'move', 'folder': 'Reading'}, {'type': 'mark_read'}]},
              {'id': 'bills', 'name': 'Invoices to Receipts', 'match': 'any',
               'conditions': [{'field': 'from', 'op': 'contains', 'value': 'pixelpine.example'},
                              {'field': 'subject', 'op': 'contains', 'value': 'invoice'}],
               'actions': [{'type': 'move', 'folder': 'Receipts'}, {'type': 'mark_read'}]},
              {'id': 'boss', 'name': 'Flag mail from Jonas', 'conditions': [{'field': 'from', 'op': 'is', 'value': 'jonas@northwind.example'}],
               'actions': [{'type': 'flag'}], 'stop': False}],
    'vacation': {'enabled': False, 'subject': 'Away until the 4th', 'body': "I'm away with little email. Back on the 4th.",
                 'start': f'{today + dt.timedelta(days=14)}', 'end': f'{today + dt.timedelta(days=26)}'}})

# Later: snooze one message, schedule a reply.
call('POST', '/api/plugins/later/snooze', {'account': acc, 'folder': 'INBOX', 'uid': uids(items, 'Your bill for November')[0],
                                           'until': int(NOW + DAY * 2)})
form('/api/plugins/later/send', {'account': acc, 'to': ['mara@example.org'], 'subject': 'Re: Coffee next week?',
                                 'text': 'Yes! Tuesday at 10?\n\n-- \nSam', 'send_at': int(NOW + DAY + HOUR * 2)})

# Calendars and contacts on Radicale.
D = '/api/plugins/dav'
dav = call('POST', f'{D}/accounts', {'url': 'http://radicale:5232/', 'username': 'me', 'password': 'pw', 'label': 'Personal'})
aid = dav['id']
for kind, name, colour in (('calendar', 'Work', 4), ('calendar', 'Home', 1), ('calendar', 'Sport', 3), ('addressbook', 'Contacts', None)):
    dav = call('POST', f'{D}/collections', {'account': aid, 'kind': kind, 'name': name, 'colour': colour})
cols = {c['name']: c['href'] for c in dav['collections']}
monday = today - dt.timedelta(days=today.weekday())


def event(cal, title, day, start=None, end=None, **kw):
    d = monday + dt.timedelta(days=day)
    f = {'title': title, 'start': f'{d}T{start}' if start else f'{d}', 'end': f'{d}T{end}' if end else f'{d + dt.timedelta(days=kw.pop("days", 1))}',
         'tz': TZ, **kw}
    if not start:
        f['all_day'] = True
    call('PUT', f'{D}/event', {'account': aid, 'calendar': cols[cal], 'fields': f})


event('Work', 'Standup', 0, '09:30', '09:45', repeat='DAILY')
event('Work', 'Planning', 0, '11:00', '12:00', location='Room 2')
event('Work', 'Design review', 2, '14:00', '15:30', location='Studio')
event('Work', '1:1 with Jonas', 1, '16:00', '16:30')
event('Work', 'Release', 3, days=1)
event('Home', 'Dentist', 1, '18:00', '19:00', location='Kifisias 12')
event('Home', 'Lunch with Iris', 3, '12:30', '13:30', location='The Greenhouse café')
event('Home', 'Book club', 3, '19:00', '21:00')
event('Sport', 'Run', 0, '07:00', '08:00')
event('Sport', 'Run', 2, '07:00', '08:00')
event('Sport', 'Climbing', 4, '18:30', '20:00')
event('Home', 'Lisbon', 7, days=3)

for fn, email, org, title, phone in (
        ('Iris Mendel', 'iris@greenhouse.example', 'The Greenhouse', 'Gardener', '+30 210 555 0142'),
        ('Jonas Berg', 'jonas@northwind.example', 'Northwind', 'Head of finance', '+49 30 5550 1188'),
        ('Noor Haddad', 'noor@studio.example', 'Studio North', 'Design lead', '+44 20 7946 0321'),
        ('Lena Fischer', 'lena@bergsteigen.example', '', '', '+43 1 555 0199'),
        ('Tomás Rivera', 'tomas@example.net', '', '', '+34 91 555 0172'),
        ('Elena Petrova', 'elena@conf.example', 'Small Web Conf', 'Programme chair', ''),
        ('Mara Okafor', 'mara@example.org', '', '', '+30 694 555 0110'),
        ('Kenji Sato', 'kenji@runclub.example', 'Run Club', 'Coach', ''),
        ('Μαρία Παπαδοπούλου', 'maria@example.gr', '', '', '+30 210 555 0177')):
    call('PUT', f'{D}/contact', {'account': aid, 'book': cols['Contacts'], 'fields': {
        'fn': fn, 'emails': [{'value': email, 'type': 'work' if org else 'home'}], 'org': org, 'title': title,
        'phones': [{'value': phone, 'type': 'cell'}] if phone else []}})

# Feeds.
for url, folder in (('http://feeds:8000/demo-garden.xml', 'Hobbies'), ('http://feeds:8000/demo-smallweb.xml', 'Tech')):
    call('POST', '/api/plugins/feeds/feeds', {'url': url, 'folder': folder})

# Trackers: check every folder (the newsletters above are archived).
TS = '/api/plugins/tracker-stats'
call('PUT', f'{TS}/scope', {'scope': 'all'})
call('POST', f'{TS}/scan')
for _ in range(90):
    p = call('GET', f'{TS}/state')['progress']
    if p['total'] and p['done'] >= p['total']:
        break
    time.sleep(2)
else:
    sys.exit('demo: the tracker scan did not finish')

# Screener: turned on, then three first-time senders arrive and wait under New senders.
call('PUT', '/api/plugins/screener/me', {'on': True})
msgs.clear()
now_ago = int(NOW - time.time())          # dated now: the screener holds mail that came after it was turned on
mk('Ana Lindqvist <ana@lindqvist-design.example>', 'Photos from the garden tour',
   "Hi! I took these on the tour last weekend and thought you'd like them. Happy to send the full set.\n\nAna",
   ago=now_ago, headers=auth('lindqvist-design.example'))
mk('Parcel Service <notice@parcel-delivery.example>', 'Your parcel is waiting: confirm the address',
   'We could not deliver your parcel.', ago=now_ago,
   html='<p>We could not deliver your parcel. <a href="http://192.0.2.44/track">Confirm your address</a> within 24 hours.</p>')
for subject in ('This week only: 70% off everything', 'Last chance: 70% off ends tonight'):
    mk('Weekly Deals <deals@shopping-blast.example>', subject, 'Huge savings inside. Unsubscribe any time.', ago=now_ago,
       headers={'List-Unsubscribe': '<mailto:unsubscribe@shopping-blast.example>'})
s = connect()
for m in msgs:
    s.send_message(m, to_addrs=[ME])
s.quit()
for _ in range(60):                       # a page sync, as a browser would; the screener moves them
    call('GET', f'/api/messages?account={acc}&folder=INBOX&limit=10')
    waiting = call('GET', '/api/plugins/screener/state')['waiting']
    if sum(w['count'] for w in waiting) >= 4:
        break
    time.sleep(2)
else:
    sys.exit('demo: the screener did not hold the new senders')

# Spam in Junk, for the Junk report: a few campaigns, most with a faked sender, and one real
# message from Jonas that the spam filter got wrong. Straight into Junk over IMAP, with the
# headers a receiving server adds.
CAMPAIGNS = [   # From, SPF/DKIM/DMARC, delivering server, its address, link hosts, subject, how many
    ('PayPaI Security <alert@paypa1-secure.example>', 'spf=fail; dkim=none; dmarc=fail (p=reject)', 'vps-301.cheaphost.example',
     '45.83.12.7', ['login.paypa1-secure.example'], 'Your account is limited', 9),
    ('Parcel Service <noreply@track-parcel.example>', 'spf=softfail; dkim=none; dmarc=fail (p=quarantine)', '', '185.220.101.4',
     ['track-parcel-now.example'], 'Your parcel is waiting: pay 1.99 EUR', 6),
    ('Crypto Gains <win@moonbag.example>', 'spf=pass; dkim=pass; dmarc=pass', 'mail.moonbag.example', '91.92.109.20',
     ['moonbag.example', 'bit.example'], 'Turn 100 into 10,000', 4),
    ('Pharmacy <sales@cheap-meds.example>', 'spf=none; dkim=none; dmarc=none', 'smtp.bulk-sender.example', '103.155.81.2',
     ['cheap-meds.example', 'bit.example'], 'Discount pills, no prescription', 3),
    ('Bank <it@northbank.example>', 'spf=fail; dkim=fail; dmarc=fail (p=reject)', 'vps-302.cheaphost.example', '45.83.12.9',
     ['northbank-verify.example'], 'Confirm your details today', 5),
]
im = imaplib.IMAP4('greenmail', 3143)
im.login(ME, 'pw')
n = 0
for frm, auth, host, ip, hosts, subject, count in CAMPAIGNS:
    for k in range(count):
        when = NOW - ((n * 7919) % 27 + 0.3) * DAY
        n += 1
        links = ' '.join(f'<a href="https://{h}/{k}">Click here</a>' for h in hosts)
        raw = (f'Received: from {host or "unknown"} ({host} [{ip}]) by mx.example.com\r\n'
               f'Authentication-Results: mx.example.com; {auth}\r\nFrom: {frm}\r\nTo: {ME}\r\nSubject: {subject}\r\n'
               f'Date: {formatdate(when, localtime=True)}\r\nMessage-ID: {make_msgid("spam")}\r\nMIME-Version: 1.0\r\n'
               f'Content-Type: text/html; charset=utf-8\r\n\r\n<p>{subject}</p>{links}\r\n')
        im.append(path['Junk'], None, imaplib.Time2Internaldate(when), raw.encode())
raw = ('Received: from mail.northwind.example (mail.northwind.example [52.97.1.10]) by mx.example.com\r\n'
       'Authentication-Results: mx.example.com; spf=pass; dkim=pass; dmarc=pass\r\n'
       f'From: Jonas Weber <jonas@northwind.example>\r\nTo: {ME}\r\nSubject: Slides for Thursday\r\n'
       f'Date: {formatdate(NOW - 2 * HOUR, localtime=True)}\r\nMessage-ID: {make_msgid("jonas")}\r\nMIME-Version: 1.0\r\n'
       'Content-Type: text/plain; charset=utf-8\r\n\r\nHere are the slides for Thursday.\r\n')
im.append(path['Junk'], None, imaplib.Time2Internaldate(NOW - 2 * HOUR), raw.encode())
im.logout()

print(f'demo: {len(msgs)} messages, folders, tags, filters, calendars, contacts, feeds and junk ready')
