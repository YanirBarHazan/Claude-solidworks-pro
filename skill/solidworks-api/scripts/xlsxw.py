"""A small .xlsx writer, standard library only (zipfile + XML): no openpyxl on the engineer's PC is needed.

    import xlsxw
    xlsxw.write(path, [xlsxw.Sheet("BOM", rows, header=True, rtl=True, widths=[6, 30, 10])])

A row is a list of cells. A cell is a str, int, float, None (empty), or a Formula("B2*C2", cached_value).
Header row: bold, shaded, frozen, with an auto filter. rtl=True shows the sheet right-to-left (Hebrew).
Formulas are recalculated by Excel when the file opens (fullCalcOnLoad); the cached value is what other readers
(and the tests) see before that."""
import datetime
import os
import re
import zipfile
from xml.sax.saxutils import escape


class Formula:
    def __init__(self, text, value=None):
        self.text = text.lstrip("=")
        self.value = value


class Sheet:
    def __init__(self, name, rows, header=True, rtl=False, widths=None, wrap_cols=()):
        self.name = re.sub(r"[\[\]:*?/\\]", "_", name)[:31] or "Sheet"
        self.rows = rows
        self.header = header
        self.rtl = rtl
        self.widths = widths
        self.wrap_cols = set(wrap_cols)


def col_letter(i):
    """0 -> A, 25 -> Z, 26 -> AA."""
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def ref(row, col):
    """0-based (row, col) -> 'B3'."""
    return f"{col_letter(col)}{row + 1}"


_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _text(v):
    return escape(_BAD_XML.sub("", str(v)))


def _cell(r, c, v, style):
    a = f' r="{ref(r, c)}"' + (f' s="{style}"' if style else "")
    if v is None or v == "":
        return f"<c{a}/>" if style else ""
    if isinstance(v, Formula):
        val = v.value
        if isinstance(val, bool) or val is None:
            return f"<c{a}><f>{_text(v.text)}</f></c>"
        if isinstance(val, (int, float)):
            return f"<c{a}><f>{_text(v.text)}</f><v>{_num(val)}</v></c>"
        return f'<c{a} t="str"><f>{_text(v.text)}</f><v>{_text(val)}</v></c>'
    if isinstance(v, bool):
        return f'<c{a} t="b"><v>{int(v)}</v></c>'
    if isinstance(v, (int, float)):
        return f"<c{a}><v>{_num(v)}</v></c>"
    return f'<c{a} t="inlineStr"><is><t xml:space="preserve">{_text(v)}</t></is></c>'


def _num(v):
    return repr(float(v)) if isinstance(v, float) else str(v)


def _width(rows, c):
    w = 6
    for row in rows[:500]:
        if c < len(row) and row[c] is not None:
            v = row[c].value if isinstance(row[c], Formula) else row[c]
            w = max(w, min(60, len(str(v)) + 2))
    return w


def _sheet_xml(s):
    ncols = max((len(r) for r in s.rows), default=1)
    widths = s.widths or [_width(s.rows, c) for c in range(ncols)]
    cols = "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths))
    view = '<sheetView workbookViewId="0"' + (' rightToLeft="1"' if s.rtl else "") + ">"
    if s.header and len(s.rows) > 1:
        view += '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
    view += "</sheetView>"
    body = []
    for r, row in enumerate(s.rows):
        cells = []
        for c, v in enumerate(row):
            style = 1 if (s.header and r == 0) else (2 if c in s.wrap_cols else 0)
            cells.append(_cell(r, c, v, style))
        body.append(f'<row r="{r + 1}">{"".join(cells)}</row>')
    auto = (f'<autoFilter ref="A1:{ref(len(s.rows) - 1, ncols - 1)}"/>' if s.header and len(s.rows) > 1 else "")
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheetViews>{view}</sheetViews><sheetFormatPr defaultRowHeight=\"15\"/>"
            f"<cols>{cols}</cols><sheetData>{''.join(body)}</sheetData>{auto}</worksheet>")


STYLES = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
          '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
          '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
          '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
          '<fill><patternFill patternType="solid"><fgColor rgb="FFDCE3F5"/><bgColor indexed="64"/></patternFill></fill>'
          '</fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
          '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
          '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
          '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
          '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">'
          '<alignment wrapText="1" vertical="top"/></xf></cellXfs>'
          '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')


def write(path, sheets, title=None):
    """Write the workbook. Raises PermissionError when the file is open in Excel (the caller picks another name)."""
    names = []
    for s in sheets:                                  # unique sheet names (Excel refuses duplicates)
        n, k = s.name, 2
        while n.lower() in (x.lower() for x in names):
            n, k = f"{s.name[:28]}_{k}", k + 1
        s.name = n
        names.append(n)
    tmp = path + ".tmp"
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                   'spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                   'spreadsheetml.styles+xml"/>'
                   '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.'
                   'core-properties+xml"/>'
                   + "".join(f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" ContentType="application/'
                             f'vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                             for i in range(len(sheets))) + "</Types>")
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
                   'officeDocument" Target="xl/workbook.xml"/>'
                   '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/'
                   'metadata/core-properties" Target="docProps/core.xml"/></Relationships>')
        z.writestr("docProps/core.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/'
                   'core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/'
                   'terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
                   f"<dc:title>{_text(title or '')}</dc:title><dc:creator>SolSmith</dc:creator>"
                   f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created></cp:coreProperties>')
        z.writestr("xl/workbook.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   + "".join(f'<sheet name="{_text(s.name)}" sheetId="{i + 1}" r:id="rId{i + 1}"/>'
                             for i, s in enumerate(sheets))
                   + '</sheets><calcPr calcId="191029" fullCalcOnLoad="1"/></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/'
                             f'2006/relationships/worksheet" Target="worksheets/sheet{i + 1}.xml"/>'
                             for i in range(len(sheets)))
                   + f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/'
                     'officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')
        z.writestr("xl/styles.xml", STYLES)
        for i, s in enumerate(sheets):
            z.writestr(f"xl/worksheets/sheet{i + 1}.xml", _sheet_xml(s))
    os.replace(tmp, path)
    return path


def free_path(path):
    """`path`, or `name (2).xlsx` ... when `path` is open in Excel (locked) - never fails on a locked file."""
    base, ext = os.path.splitext(path)
    k = 1
    cand = path
    while True:
        try:
            if os.path.exists(cand):
                with open(cand, "a+b"):
                    pass
            return cand
        except PermissionError:
            k += 1
            cand = f"{base} ({k}){ext}"
