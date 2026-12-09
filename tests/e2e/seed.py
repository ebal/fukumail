"""Seed GreenMail for the end-to-end tests: a thread, a tracked newsletter with
List-Unsubscribe, nested quotes, an attachment and a message to an alias."""
import smtplib
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

msgs = []



def tiny_png(w=40, h=24):
    """A small valid PNG: a lavender block (for the picture preview)."""
    import struct
    import zlib

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + bytes((180, 160, 230)) * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def _zip(files):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def tiny_docx():
    """A small Word document: a heading, a bold line and a table."""
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    return _zip({"[Content_Types].xml": "<Types/>",
                 "word/styles.xml": f'<w:styles {w}><w:style w:styleId="Heading1"><w:name w:val="heading 1"/></w:style></w:styles>',
                 "word/document.xml": f'<w:document {w}><w:body>'
                 '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Meeting minutes</w:t></w:r></w:p>'
                 '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>Decided:</w:t></w:r><w:r><w:t xml:space="preserve"> ship it.</w:t></w:r></w:p>'
                 '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Who</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>What</w:t></w:r></w:p></w:tc></w:tr>'
                 '<w:tr><w:tc><w:p><w:r><w:t>Ada</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Tests</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
                 '</w:body></w:document>'})


def tiny_xlsx():
    """A small Excel workbook with two sheets."""
    s = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    r = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    rel = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'
    sheet = lambda rows: f'<worksheet {s}><sheetData>' + "".join(  # noqa: E731
        f'<row r="{i}">' + "".join(f'<c r="{chr(65 + j)}{i}" t="inlineStr"><is><t>{v}</t></is></c>' if isinstance(v, str)
                                   else f'<c r="{chr(65 + j)}{i}"><v>{v}</v></c>' for j, v in enumerate(row)) + "</row>"
        for i, row in enumerate(rows, 1)) + "</sheetData></worksheet>"
    return _zip({"xl/workbook.xml": f'<workbook {s} {r}><sheets><sheet name="Budget" sheetId="1" r:id="rId1"/>'
                                    '<sheet name="Notes" sheetId="2" r:id="rId2"/></sheets></workbook>',
                 "xl/_rels/workbook.xml.rels": f'<Relationships {rel}><Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
                                               '<Relationship Id="rId2" Target="worksheets/sheet2.xml"/></Relationships>',
                 "xl/worksheets/sheet1.xml": sheet([["Item", "Cost"], ["Laptop", 1200], ["Desk", 350.5]]),
                 "xl/worksheets/sheet2.xml": sheet([["Ask finance"]])})


def tiny_pdf(pages):
    """A small valid PDF with one line of text per page (for the PDF preview)."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 28 Tf 72 700 Td ({text}) Tj ET".encode()
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream.decode()}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objs)} 0 R /Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)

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
        m.add_attachment(tiny_pdf(['Quarterly report', 'Page two: the numbers']), maintype='application', subtype='pdf', filename='quarterly-report.pdf')
        m.add_attachment(tiny_png(), maintype='image', subtype='png', filename='chart.png')
        m.add_attachment('Totals\nQ1 12\nQ2 15\n<b>not bold</b>\n'.encode(), maintype='text', subtype='plain', filename='notes.txt')
        m.add_attachment(tiny_docx(), maintype='application', subtype='vnd.openxmlformats-officedocument.wordprocessingml.document', filename='minutes.docx')
        m.add_attachment(tiny_xlsx(), maintype='application', subtype='vnd.openxmlformats-officedocument.spreadsheetml.sheet', filename='budget.xlsx')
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

def connect(deadline=60):
    """Sign in to GreenMail's SMTP, retrying until `deadline` seconds have passed: it can
    refuse the first sign-ins after it starts. Uses AUTH PLAIN only: smtplib.login() would
    fall back to AUTH LOGIN, which GreenMail always rejects (it doesn't take LOGIN's initial
    response), and that error would hide the real one."""
    started = time.monotonic()
    while True:
        s = None
        try:
            s = smtplib.SMTP('greenmail', 3025, timeout=15)
            s.ehlo()
            s.user, s.password = 'me@example.com', 'pw'
            s.auth('PLAIN', s.auth_plain)
            return s
        except (smtplib.SMTPException, OSError) as exc:
            if s is not None:
                s.close()
            waited = time.monotonic() - started
            if waited > deadline:
                raise
            print(f'seed: GreenMail not ready after {waited:.0f}s ({type(exc).__name__}: {exc}), retrying', flush=True)
            time.sleep(1)


if __name__ == '__main__':      # demo.py imports the helpers above without sending these
    s = connect()
    for m in msgs:
        s.send_message(m, to_addrs=['me@example.com'])
    s.quit()
    print('sent', len(msgs))
