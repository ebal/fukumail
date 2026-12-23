"""Office previews: Word, Excel, PowerPoint and OpenDocument files read into plain data."""
import io
import zipfile

import pytest
from conftest import load_plugin

office = load_plugin("attachment-preview").office

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
REL = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'
RNS = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def zipped(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def docx(body, styles=""):
    return zipped({
        "[Content_Types].xml": "<Types/>",
        "word/document.xml": f'<w:document {W}><w:body>{body}</w:body></w:document>',
        "word/styles.xml": f'<w:styles {W}>{styles}</w:styles>',
    })


def p(text, style=None, bold=False, num=None):
    ppr = ""
    if style or num is not None:
        ppr = "<w:pPr>" + (f'<w:pStyle w:val="{style}"/>' if style else "") + \
              (f'<w:numPr><w:ilvl w:val="{num}"/><w:numId w:val="1"/></w:numPr>' if num is not None else "") + "</w:pPr>"
    rpr = "<w:rPr><w:b/></w:rPr>" if bold else ""
    return f"<w:p>{ppr}<w:r>{rpr}<w:t xml:space=\"preserve\">{text}</w:t></w:r></w:p>"


def test_word_document():
    styles = '<w:style w:styleId="1"><w:name w:val="heading 1"/></w:style><w:style w:styleId="Title"><w:name w:val="Title"/></w:style>'
    body = (p("Report", "Title") + p("Τίτλος", "1") + p("Plain ") + p("Bold", bold=True) + p("item", num=0) + p("sub", num=1)
            + "<w:tbl><w:tr><w:tc>" + p("A1") + "</w:tc><w:tc>" + p("B1") + "</w:tc></w:tr></w:tbl>")
    out = office.preview(docx(body, styles))
    assert out["format"] == "docx" and out["kind"] == "document"
    b = out["blocks"]
    assert b[0] == {"t": "h", "level": 1, "runs": [{"text": "Report"}]}
    assert b[1]["t"] == "h" and b[1]["level"] == 2 and b[1]["runs"][0]["text"] == "Τίτλος"   # localized style id
    assert b[3]["runs"] == [{"text": "Bold", "b": True}]
    assert (b[4]["t"], b[4]["level"], b[5]["level"]) == ("li", 0, 1)
    assert b[6] == {"t": "table", "rows": [["A1", "B1"]]}


def test_word_markup_in_text_is_just_text():
    out = office.preview(docx(p("&lt;script&gt;alert(1)&lt;/script&gt;")))
    assert out["blocks"][0]["runs"][0]["text"] == "<script>alert(1)</script>"     # escaped by the browser side


def test_excel_workbook():
    files = {
        "xl/workbook.xml": f'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" {RNS}><sheets>'
                           '<sheet name="Sales" sheetId="1" r:id="rId1"/><sheet name="Secret" sheetId="2" state="hidden" r:id="rId2"/>'
                           '</sheets></workbook>',
        "xl/_rels/workbook.xml.rels": f'<Relationships {REL}><Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
                                      '<Relationship Id="rId2" Target="/xl/worksheets/sheet2.xml"/></Relationships>',
        "xl/sharedStrings.xml": '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>Month</t></si>'
                                '<si><r><t>To</t></r><r><t>tal</t></r></si></sst>',
        "xl/styles.xml": '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><cellXfs count="2">'
                         '<xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>',
        "xl/worksheets/sheet1.xml": '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                                    '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="s"><v>1</v></c></row>'
                                    '<row r="3"><c r="A3" s="1"><v>46359</v></c><c r="B3" t="b"><v>1</v></c><c r="C3"><v>12.50</v></c></row>'
                                    '</sheetData></worksheet>',
        "xl/worksheets/sheet2.xml": "<worksheet/>",
    }
    out = office.preview(zipped(files))
    assert out["kind"] == "sheets" and [s["name"] for s in out["sheets"]] == ["Sales"]
    assert out["sheets"][0]["rows"] == [["Month", "", "Total"], ["", "", ""], ["2026-12-03", "TRUE", "12.5"]]


def test_powerpoint_slides():
    pns = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'

    def slide(title, text):
        return (f'<p:sld {pns}><p:cSld><p:spTree>'
                f'<p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr><p:txBody><a:p><a:r><a:t>{title}</a:t></a:r></a:p></p:txBody></p:sp>'
                f'<p:sp><p:nvSpPr><p:nvPr/></p:nvSpPr><p:txBody><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody></p:sp>'
                '</p:spTree></p:cSld></p:sld>')
    files = {
        "ppt/presentation.xml": f'<p:presentation {pns} {RNS}><p:sldIdLst><p:sldId id="256" r:id="rId2"/><p:sldId id="257" r:id="rId1"/>'
                                '</p:sldIdLst></p:presentation>',
        "ppt/_rels/presentation.xml.rels": f'<Relationships {REL}><Relationship Id="rId1" Target="slides/slide2.xml"/>'
                                           '<Relationship Id="rId2" Target="slides/slide1.xml"/></Relationships>',
        "ppt/slides/slide1.xml": slide("Hello", "First point"),
        "ppt/slides/slide2.xml": slide("Bye", "Last point"),
    }
    out = office.preview(zipped(files))
    assert [(s["title"], s["paras"]) for s in out["slides"]] == [("Hello", ["First point"]), ("Bye", ["Last point"])]


ODF = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
       'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"')


def odf(mime, body):
    return zipped({"mimetype": mime, "content.xml": f"<office:document-content {ODF}><office:body>{body}</office:body></office:document-content>"})


def test_opendocument_text_and_sheet():
    out = office.preview(odf("application/vnd.oasis.opendocument.text",
                             '<office:text><text:h text:outline-level="1">Title</text:h><text:p>a<text:s text:c="2"/>b</text:p>'
                             '<text:list><text:list-item><text:p>one</text:p></text:list-item></text:list></office:text>'))
    assert out["format"] == "odt"
    assert [(b["t"], b["runs"][0]["text"]) for b in out["blocks"]] == [("h", "Title"), ("p", "a  b"), ("li", "one")]
    out = office.preview(odf("application/vnd.oasis.opendocument.spreadsheet",
                             '<office:spreadsheet><table:table table:name="T"><table:table-row><table:table-cell><text:p>x</text:p></table:table-cell>'
                             '<table:table-cell table:number-columns-repeated="2"><text:p>y</text:p></table:table-cell>'
                             '<table:table-cell table:number-columns-repeated="16000"/></table:table-row>'
                             '<table:table-row table:number-rows-repeated="1048570"><table:table-cell/></table:table-row></table:table></office:spreadsheet>'))
    assert out["sheets"] == [{"name": "T", "rows": [["x", "y", "y"]], "truncated": False}]     # huge repeats don't blow up


def test_refuses_unsafe_or_wrong_files():
    with pytest.raises(office.OfficeError):
        office.preview(b"%PDF-1.4")
    with pytest.raises(office.OfficeError):
        office.preview(zipped({"readme.txt": "hi"}))
    doc = '<?xml version="1.0" encoding="{enc}"?><!DOCTYPE w:document [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]>' \
          f'<w:document {W}><w:body><w:p><w:r><w:t>&b;</w:t></w:r></w:p></w:body></w:document>'
    for enc in ("utf-8", "utf-16"):         # a byte search for "<!ENTITY" misses UTF-16
        bomb = zipped({"[Content_Types].xml": "<Types/>", "word/document.xml": doc.format(enc=enc.upper()).encode(enc)})
        with pytest.raises(office.OfficeError, match="safely"):
            office.preview(bomb)
    big = zipped({"word/document.xml": "<a>" + "x" * (office.MAX_MEMBER + 10) + "</a>"})
    with pytest.raises(office.OfficeError, match="too large"):
        office.preview(big)


def test_a_wrong_number_does_not_stop_the_preview():
    assert office.preview(docx(p("One", num="x")))["blocks"][0]["runs"][0]["text"] == "One"
    body = '<text:h text:outline-level="big">Title</text:h>'
    assert office.preview(odf("application/vnd.oasis.opendocument.text", f"<office:text>{body}</office:text>"))["blocks"]


def test_locked_and_absurd_files_are_refused_with_a_reason():
    deep = "<text:span>" * 5000 + "x" + "</text:span>" * 5000
    nested = odf("application/vnd.oasis.opendocument.text", f"<office:text><text:p>{deep}</text:p></office:text>")
    locked = bytearray(docx(p("One")))
    at = 0
    while (at := locked.find(b"PK\x01\x02", at)) >= 0:       # the "encrypted" bit of every entry
        locked[at + 8] |= 1
        at += 4
    at = 0
    while (at := locked.find(b"PK\x03\x04", at)) >= 0:
        locked[at + 6] |= 1
        at += 4
    for data in (nested, bytes(locked)):
        with pytest.raises(office.OfficeError, match="Download it"):
            office.preview(data)
