"""Seed GreenMail for the end-to-end tests: a thread, a tracked newsletter with
List-Unsubscribe, nested quotes, an attachment and a message to an alias."""
import smtplib
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

msgs = []


def mk(frm, subj, body, **kw):
    m = EmailMessage()
    m['From'] = frm
    m['To'] = kw.get('to', 'me@example.com')
    m['Subject'] = subj
    m['Date'] = formatdate(time.time() - kw.get('ago', 0))
    mid = kw.get('mid') or make_msgid(domain='example.org')
    if kw.get('msgid', True):
        m['Message-ID'] = mid
    for k, v in kw.get('headers', {}).items():
        m[k] = v
    m.set_content(body)
    if kw.get('html'):
        m.add_alternative(kw['html'], subtype='html')
    if kw.get('attach'):
        m.add_attachment(b'%PDF-1.4 fake', maintype='application', subtype='pdf', filename='quarterly-report.pdf')
    msgs.append(m)
    return mid


mk('Ada Lovelace <ada@example.org>', 'Notes on the Analytical Engine',
   "Hi,\n\nHere are my notes. See https://example.org/notes for more.\n\n"
   "I think the engine might act upon other things besides number.\n\n"
   "On Monday, you wrote:\n> Can you send the notes?\n>> Original: are the notes ready?\n>>> Even older: hello\n> Thanks\n> really\n\n-- \nAda",
   ago=600, headers={'Authentication-Results': 'mx.example.com; spf=pass smtp.mailfrom=example.org; dkim=pass header.d=example.org; '
                                               'dmarc=pass (p=reject) header.from=example.org'})
mk('Newsletter <news@shop.example>', 'Autumn sale 🍂 — 30% off', 'Plain fallback', ago=3600,
   html='<html><body><div style="padding:24px"><h1 style="color:#a6543a">Autumn sale</h1>'
        '<img src="https://picsum.photos/seed/leaf/480/200" width=480 height=200 alt="Leaves">'
        '<p>Up to <b>30%</b> off. <a href="https://shop.example/sale?utm_source=nl&amp;utm_medium=email&amp;id=7">Shop now</a></p>'
        '<img src="https://shop.list-manage.com/track/open.php?u=abc&id=def" width="1" height="1">'
        '<img src="https://t.sendgrid.net/wf/open?upn=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" style="display:none">'
        '</div></body></html>',
   headers={'Authentication-Results': 'mx.example.com; spf=softfail smtp.mailfrom=shop.example; dkim=none; dmarc=fail header.from=shop.example',
            'List-Unsubscribe': '<mailto:unsub@shop.example?subject=unsubscribe>, <https://shop.example/unsub?u=1>',
            'List-Unsubscribe-Post': 'List-Unsubscribe=One-Click'})
mk('Grace Hopper <grace@navy.example>', 'Report attached', 'Report attached. Let me know what you think.', ago=86400, attach=True)
mk('Μαρία Παπαδοπούλου <maria@example.gr>', 'Ελληνικά: καλημέρα', 'Καλημέρα! Τα λέμε αύριο στο συνέδριο για τους υπολογιστές.', ago=86400 * 20)
mk('Linus <linus@example.com>', 'No Message-ID here', 'This one has no Message-ID header.', ago=86400 * 40, msgid=False)
# a three-message thread
root = mk('Alan Turing <alan@example.net>', 'Lunch on Thursday?', 'Are you free for lunch on Thursday? The usual place.', ago=86400 * 3)
r1 = mk('Alan Turing <alan@example.net>', 'Re: Lunch on Thursday?', 'Also, bring the enigma notes.\n\n> Are you free for lunch on Thursday?', ago=86400 * 2,
        headers={'In-Reply-To': root, 'References': root})
mk('Alan Turing <alan@example.net>', 'Re: Lunch on Thursday?', 'Make it 12:30 then.\n\n> Also, bring the enigma notes.\n>> Are you free for lunch?', ago=3000,
   headers={'In-Reply-To': r1, 'References': f'{root} {r1}'})
# a word far past the snippet: only the local-index plugin can find it
mk('Bob <bob@example.org>', 'Long read', 'Intro line. ' * 60 + '\nThe secret word is zanzibarian.\n', ago=900)
# sent to an alias
mk('Hedy Lamarr <hedy@example.com>', 'Frequency hopping', 'Sent to your alias address. The rhythm is the key.', ago=7200, to='hello@example.com')

for attempt in range(10):   # GreenMail can refuse the first logins right after it starts
    try:
        s = smtplib.SMTP('greenmail', 3025)
        s.login('me@example.com', 'pw')
        break
    except (smtplib.SMTPException, OSError):
        if attempt == 9:
            raise
        time.sleep(2)
for m in msgs:
    s.send_message(m, to_addrs=['me@example.com'])
s.quit()
print('sent', len(msgs))
