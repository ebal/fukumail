"""Reads Office files (Word, Excel, PowerPoint and their OpenDocument cousins) into plain
data for a preview: headings, paragraphs with bold/italic, lists, tables, sheets, slides.

No LibreOffice and no third-party code: these formats are zip files of XML, read with the
standard library. It is a preview, not a renderer: pictures, charts, colours, fonts and
layout are left out. Untrusted input is kept in bounds: zip members are size-checked
before they are read, XML with a DOCTYPE (entity tricks) is refused, and the output is
capped.
"""
import datetime
import io
import re
import xml.etree.ElementTree as ET
import zipfile

MAX_MEMBER = 30 * 1024 * 1024          # bytes of one XML file inside the zip
MAX_TOTAL = 60 * 1024 * 1024           # bytes read from one file in all
MAX_BLOCKS = 3000                      # paragraphs and tables of a document
MAX_ROWS, MAX_COLS = 500, 40           # per sheet or table
MAX_SHEETS, MAX_SLIDES = 12, 200

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
OT = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
TX = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
TB = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
DR = "{urn:oasis:names:tc:opendocument:xmlns:drawing:1.0}"

ODF_KINDS = {"application/vnd.oasis.opendocument.text": "odt",
             "application/vnd.oasis.opendocument.spreadsheet": "ods",
             "application/vnd.oasis.opendocument.presentation": "odp"}
DATE_FORMATS = set(range(14, 23)) | {45, 46, 47}


class OfficeError(ValueError):
    """The file can't be previewed; the message is for people."""


class _NoDoctype(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise OfficeError("This file has content that can't be previewed safely.")


class _Zip:
    def __init__(self, data):
        try:
            self.z = zipfile.ZipFile(io.BytesIO(bytes(data)))
        except (zipfile.BadZipFile, ValueError) as exc:
            raise OfficeError("This file is damaged or isn't an Office file.") from exc
        self.names = set(self.z.namelist())
        self.read_total = 0

    def has(self, name):
        return name in self.names

    def raw(self, name):
        try:
            info = self.z.getinfo(name)
        except KeyError:
            return None
        if info.file_size > MAX_MEMBER or self.read_total + info.file_size > MAX_TOTAL:
            raise OfficeError("This file is too large to preview here.")
        with self.z.open(info) as fh:
            data = fh.read(MAX_MEMBER + 1)      # the size in the header can lie
        if len(data) > MAX_MEMBER:
            raise OfficeError("This file is too large to preview here.")
        self.read_total += len(data)
        return data

    def xml(self, name):
        data = self.raw(name)
        if data is None:
            return None
        # Office files never have a DOCTYPE. Refused by the parser itself, before any entity
        # is declared, so it holds in every encoding (a byte search misses UTF-16).
        parser = ET.XMLParser(target=_NoDoctype())
        try:
            parser.feed(data)
            return parser.close()
        except ET.ParseError as exc:
            raise OfficeError("This file is damaged.") from exc

    def rels(self, name):
        """Relationship id → target path, for part `name` (e.g. word/document.xml)."""
        folder, _, base = name.rpartition("/")
        root = self.xml(f"{folder}/_rels/{base}.rels")
        out = {}
        for r in (root if root is not None else []):
            target = r.get("Target") or ""
            if r.get("TargetMode") == "External":
                continue
            path = target.lstrip("/") if target.startswith("/") else _join(folder, target)
            out[r.get("Id")] = path
        return out


def _join(folder, target):
    parts = (folder.split("/") if folder else []) + target.split("/")
    out = []
    for p in parts:
        if p == "..":
            if out:
                out.pop()
        elif p and p != ".":
            out.append(p)
    return "/".join(out)


def kind_of(data):
    """'docx' | 'xlsx' | 'pptx' | 'odt' | 'ods' | 'odp' from the bytes, or None."""
    if not bytes(data[:4]) == b"PK\x03\x04":
        return None
    try:
        z = _Zip(data)
    except OfficeError:
        return None
    if z.has("word/document.xml"):
        return "docx"
    if z.has("xl/workbook.xml"):
        return "xlsx"
    if z.has("ppt/presentation.xml"):
        return "pptx"
    if z.has("mimetype"):
        mt = (z.raw("mimetype") or b"").decode("ascii", "replace").strip()
        return ODF_KINDS.get(mt)
    return None


def _int(value, default):
    """A number from the file; the default when it's missing or not a number."""
    try:
        return int(value or default)
    except ValueError:
        return default


def preview(data):
    try:
        kind = kind_of(data)
        if not kind:
            raise OfficeError("This isn't a Word, Excel, PowerPoint or OpenDocument file.")
        z = _Zip(data)
        out = {"docx": _docx, "xlsx": _xlsx, "pptx": _pptx, "odt": _odt, "ods": _ods, "odp": _odp}[kind](z)
    except OfficeError:
        raise
    except Exception as exc:  # noqa: BLE001 - a password, a damaged zip, text nested thousands deep...
        raise OfficeError("This file is damaged or protected with a password. Download it to open it.") from exc
    out["format"] = kind
    return out


def _on(el, attr=W + "val"):
    """A Word on/off property such as <w:b/> or <w:b w:val="0"/>."""
    return el is not None and (el.get(attr) or "true").lower() not in ("0", "false", "none")


# --- Word ----------------------------------------------------------------------------

def _docx_runs(p):
    runs = []
    for r in p.iter(W + "r"):
        text = []
        for el in r:
            if el.tag == W + "t":
                text.append(el.text or "")
            elif el.tag == W + "tab":
                text.append("\t")
            elif el.tag in (W + "br", W + "cr"):
                text.append("\n")
        if not text:
            continue
        rpr = r.find(W + "rPr")
        run = {"text": "".join(text)}
        if rpr is not None:
            if _on(rpr.find(W + "b")):
                run["b"] = True
            if _on(rpr.find(W + "i")):
                run["i"] = True
            u = rpr.find(W + "u")
            if u is not None and (u.get(W + "val") or "single") != "none":
                run["u"] = True
        if runs and {k: v for k, v in runs[-1].items() if k != "text"} == {k: v for k, v in run.items() if k != "text"}:
            runs[-1]["text"] += run["text"]
        else:
            runs.append(run)
    return runs


def _docx_text(el):
    return "\n".join("".join(r["text"] for r in _docx_runs(p)) for p in el.iter(W + "p")).strip()


def _docx(z):
    root = z.xml("word/document.xml")
    styles = {}
    st = z.xml("word/styles.xml")
    if st is not None:
        for s in st.iter(W + "style"):
            name = s.find(W + "name")
            styles[s.get(W + "styleId")] = (name.get(W + "val") if name is not None else "").lower()
    body = root.find(W + "body") if root is not None else None
    blocks, truncated = [], False
    for el in (body if body is not None else []):
        if len(blocks) >= MAX_BLOCKS:
            truncated = True
            break
        if el.tag == W + "p":
            ppr = el.find(W + "pPr")
            style = ""
            level = None
            if ppr is not None:
                ps = ppr.find(W + "pStyle")
                sid = ps.get(W + "val") if ps is not None else ""
                style = styles.get(sid, sid or "").lower()
                num = ppr.find(W + "numPr")
                if num is not None:
                    lvl = num.find(W + "ilvl")
                    level = _int(lvl.get(W + "val"), 0) if lvl is not None else 0
            runs = _docx_runs(el)
            if not runs:
                if blocks and blocks[-1]["t"] != "gap":
                    blocks.append({"t": "gap"})
                continue
            m = re.match(r"heading\s*(\d)", style)
            if style == "title":
                blocks.append({"t": "h", "level": 1, "runs": runs})
            elif m:
                blocks.append({"t": "h", "level": min(int(m.group(1)) + 1, 4), "runs": runs})
            elif level is not None:
                blocks.append({"t": "li", "level": min(level, 6), "runs": runs})
            else:
                blocks.append({"t": "p", "runs": runs})
        elif el.tag == W + "tbl":
            rows = []
            for tr in el.iter(W + "tr"):
                if len(rows) >= MAX_ROWS:
                    truncated = True
                    break
                rows.append([_docx_text(tc) for tc in tr.findall(W + "tc")][:MAX_COLS])
            if rows:
                blocks.append({"t": "table", "rows": rows})
    while blocks and blocks[-1]["t"] == "gap":
        blocks.pop()
    return {"kind": "document", "blocks": blocks, "truncated": truncated}


# --- Excel ---------------------------------------------------------------------------

def _col(ref):
    n = 0
    for ch in re.match(r"[A-Z]*", ref or "").group(0):
        n = n * 26 + (ord(ch) - 64)
    return max(n - 1, 0)


def _number(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v or ""
    if f.is_integer() and abs(f) < 1e15:
        return str(int(f))
    return f"{f:.10g}"


def _excel_date(v, date1904=False):
    try:
        days = float(v)
    except (TypeError, ValueError):
        return v
    base = datetime.datetime(1904, 1, 1) if date1904 else datetime.datetime(1899, 12, 30)
    try:
        d = base + datetime.timedelta(days=days)
    except OverflowError:
        return _number(v)
    return d.strftime("%Y-%m-%d") if days == int(days) else d.strftime("%Y-%m-%d %H:%M")


def _date_styles(z):
    """Indexes of cell styles that show dates."""
    root = z.xml("xl/styles.xml")
    if root is None:
        return set()
    custom = {}
    fmts = root.find(S + "numFmts")
    for f in (fmts if fmts is not None else []):
        code = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", f.get("formatCode") or "").lower()
        custom[_int(f.get("numFmtId"), 0)] = bool(re.search(r"[dy]|m{3,}", code)) or ("m" in code and ("d" in code or "y" in code))
    out = set()
    xfs = root.find(S + "cellXfs")
    for i, xf in enumerate(xfs if xfs is not None else []):
        fid = _int(xf.get("numFmtId"), 0)
        if fid in DATE_FORMATS or custom.get(fid):
            out.add(i)
    return out


def _xlsx(z):
    wb = z.xml("xl/workbook.xml")
    rels = z.rels("xl/workbook.xml")
    pr = wb.find(S + "workbookPr") if wb is not None else None
    date1904 = _on(pr, "date1904") if pr is not None and pr.get("date1904") else False
    shared = []
    ss = z.xml("xl/sharedStrings.xml")
    for si in (ss if ss is not None else []):
        shared.append("".join(t.text or "" for t in si.iter(S + "t")))
    dates = _date_styles(z)
    sheets = []
    sheet_list = wb.find(S + "sheets") if wb is not None else None
    for sh in (sheet_list if sheet_list is not None else []):
        if len(sheets) >= MAX_SHEETS:
            break
        if sh.get("state") in ("hidden", "veryHidden"):
            continue
        path = rels.get(sh.get(R + "id"))
        root = z.xml(path) if path else None
        rows, truncated, width = [], False, 0
        data = root.find(S + "sheetData") if root is not None else None
        for row in (data if data is not None else []):
            if len(rows) >= MAX_ROWS:
                truncated = True
                break
            cells = {}
            for i, c in enumerate(row.findall(S + "c")):
                col = _col(c.get("r")) if c.get("r") else i
                if col >= MAX_COLS:
                    truncated = True
                    continue
                t = c.get("t")
                v = c.find(S + "v")
                v = v.text if v is not None else None
                if t == "s":
                    try:
                        val = shared[int(v)]
                    except (TypeError, ValueError, IndexError):
                        val = ""
                elif t == "inlineStr":
                    val = "".join(x.text or "" for x in c.iter(S + "t"))
                elif t == "b":
                    val = "TRUE" if v == "1" else "FALSE"
                elif t in ("str", "e"):
                    val = v or ""
                elif v is not None and _int(c.get("s"), 0) in dates:
                    val = _excel_date(v, date1904)
                else:
                    val = _number(v) if v is not None else ""
                if val != "":
                    cells[col] = val
            r = _int(row.get("r"), len(rows) + 1) - 1
            if cells:
                while len(rows) < r and len(rows) < MAX_ROWS:
                    rows.append([])            # keep blank rows between filled ones
                width = max(width, max(cells) + 1)
                rows.append(cells)
        grid = [[(r.get(i, "") if isinstance(r, dict) else "") for i in range(width)] for r in rows]
        sheets.append({"name": sh.get("name") or f"Sheet {len(sheets) + 1}", "rows": grid, "truncated": truncated})
    return {"kind": "sheets", "sheets": sheets}


# --- PowerPoint ----------------------------------------------------------------------

def _pptx(z):
    pres = z.xml("ppt/presentation.xml")
    rels = z.rels("ppt/presentation.xml")
    slides = []
    ids = pres.find(P + "sldIdLst") if pres is not None else None
    for sid in (ids if ids is not None else []):
        if len(slides) >= MAX_SLIDES:
            break
        path = rels.get(sid.get(R + "id"))
        root = z.xml(path) if path else None
        if root is None:
            continue
        title, paras = "", []
        for sp in root.iter(P + "sp"):
            ph = sp.find(f"{P}nvSpPr/{P}nvPr/{P}ph")
            texts = ["".join(t.text or "" for t in p.iter(A + "t")).strip() for p in sp.iter(A + "p")]
            texts = [t for t in texts if t]
            if not texts:
                continue
            if ph is not None and ph.get("type") in ("title", "ctrTitle") and not title:
                title = " ".join(texts)
            else:
                paras += texts
        for tbl in root.iter(A + "tbl"):
            for tr in tbl.iter(A + "tr"):
                cells = ["".join(t.text or "" for t in tc.iter(A + "t")).strip() for tc in tr.iter(A + "tc")]
                if any(cells):
                    paras.append(" · ".join(cells))
        slides.append({"n": len(slides) + 1, "title": title, "paras": paras[:200]})
    return {"kind": "slides", "slides": slides}


# --- OpenDocument --------------------------------------------------------------------

def _odf_text(el):
    out = [el.text or ""]
    for ch in el:
        if ch.tag == TX + "s":
            out.append(" " * min(_int(ch.get(TX + "c"), 1), 100))
        elif ch.tag == TX + "tab":
            out.append("\t")
        elif ch.tag == TX + "line-break":
            out.append("\n")
        elif ch.tag in (OT + "annotation", TX + "note"):
            pass
        else:
            out.append(_odf_text(ch))
        out.append(ch.tail or "")
    return "".join(out)


def _odf_cells(row):
    cells = []
    for c in row:
        if c.tag not in (TB + "table-cell", TB + "covered-table-cell"):
            continue
        rep = min(_int(c.get(TB + "number-columns-repeated"), 1), MAX_COLS)
        val = "\n".join(_odf_text(p) for p in c.iter(TX + "p")).strip()
        cells += [val] * rep
        if len(cells) >= MAX_COLS:
            break
    while cells and not cells[-1]:
        cells.pop()
    return cells[:MAX_COLS]


def _odf_rows(table):
    rows, truncated = [], False
    for row in table.iter(TB + "table-row"):
        cells = _odf_cells(row)
        rep = _int(row.get(TB + "number-rows-repeated"), 1)
        for _ in range(min(rep, MAX_ROWS) if cells else min(rep, 1)):
            if len(rows) >= MAX_ROWS:
                truncated = True
                break
            rows.append(cells)
    while rows and not rows[-1]:
        rows.pop()
    width = max((len(r) for r in rows), default=0)
    return [r + [""] * (width - len(r)) for r in rows], truncated


def _odf_body(z, name):
    root = z.xml("content.xml")
    body = root.find(OT + "body") if root is not None else None
    return body.find(OT + name) if body is not None else None


def _odt(z):
    blocks, state = [], {"truncated": False}

    def walk(el, depth=-1):
        for ch in el:
            if len(blocks) >= MAX_BLOCKS:
                state["truncated"] = True
                return
            if ch.tag == TX + "h":
                text = _odf_text(ch).strip()
                if text:
                    lvl = _int(ch.get(TX + "outline-level"), 1)
                    blocks.append({"t": "h", "level": min(lvl + 1, 4), "runs": [{"text": text}]})
            elif ch.tag == TX + "p":
                text = _odf_text(ch).strip()
                if text:
                    blocks.append({"t": "li", "level": depth, "runs": [{"text": text}]} if depth >= 0 else {"t": "p", "runs": [{"text": text}]})
            elif ch.tag == TX + "list":
                walk(ch, min(depth + 1, 6))
            elif ch.tag == TX + "list-item":
                walk(ch, depth)
            elif ch.tag == TB + "table":
                rows, cut = _odf_rows(ch)
                state["truncated"] |= cut
                if rows:
                    blocks.append({"t": "table", "rows": rows})
            elif ch.tag in (TX + "section", TX + "soft-page-break") or ch.tag.startswith(TX):
                walk(ch, depth)
    text = _odf_body(z, "text")
    if text is not None:
        walk(text)
    return {"kind": "document", "blocks": blocks, "truncated": state["truncated"]}


def _ods(z):
    sheet = _odf_body(z, "spreadsheet")
    sheets = []
    for t in (sheet.findall(TB + "table") if sheet is not None else [])[:MAX_SHEETS]:
        rows, cut = _odf_rows(t)
        sheets.append({"name": t.get(TB + "name") or f"Sheet {len(sheets) + 1}", "rows": rows, "truncated": cut})
    return {"kind": "sheets", "sheets": sheets}


def _odp(z):
    pres = _odf_body(z, "presentation")
    slides = []
    for page in (pres.findall(DR + "page") if pres is not None else [])[:MAX_SLIDES]:
        paras = [t for t in (_odf_text(p).strip() for p in page.iter(TX + "p")) if t]
        title = ""
        for frame in page.iter(DR + "frame"):
            if frame.get("{urn:oasis:names:tc:opendocument:xmlns:presentation:1.0}class") == "title":
                title = " ".join(t for t in (_odf_text(p).strip() for p in frame.iter(TX + "p")) if t)
                if title and paras and paras[0] == title:
                    paras = paras[1:]
                break
        slides.append({"n": len(slides) + 1, "title": title, "paras": paras[:200]})
    return {"kind": "slides", "slides": slides}
