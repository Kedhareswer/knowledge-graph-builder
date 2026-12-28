"""Turn files into two simple shapes: text (cut into chunks) or tables (rows)."""

import csv
import hashlib
import io
import json
import re
import uuid

CHUNK_SIZE = 2500  # characters
MAX_ROWS = 50000


def read_file(filename, raw):
    """Returns a list of sources. A workbook can hold several tables."""
    kind = filename.rsplit(".", 1)[-1].lower() if "." in filename else "txt"
    if kind == "pdf":
        from pypdf import PdfReader

        text = "\n\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(raw)).pages)
        if not text.strip():
            raise ValueError(f"{filename} has no readable text. It may be a scan.")
        return [text_source(filename, text)]
    if kind == "docx":
        from docx import Document

        doc = Document(io.BytesIO(raw))
        found = [text_source(filename, "\n\n".join(p.text for p in doc.paragraphs if p.text.strip()))]
        for i, table in enumerate(doc.tables, 1):
            rows = [[c.text for c in r.cells] for r in table.rows]
            found.append(table_source(f"{filename}, table {i}", rows))
        return [s for s in found if s and (s.get("text") or s.get("rows"))]
    if kind in ("xlsx", "xlsm"):
        from openpyxl import load_workbook

        book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        many = len(book.sheetnames) > 1
        found = [
            table_source(f"{filename}, {s.title}" if many else filename, [list(r) for r in s.iter_rows(values_only=True)])
            for s in book.worksheets
        ]
        return [s for s in found if s]
    if kind in ("doc", "xls", "ppt", "pptx", "png", "jpg", "jpeg", "gif", "zip", "exe"):
        raise ValueError(f"{filename}: .{kind} isn't supported. Use txt, md, csv, json, xlsx, docx or pdf.")
    text = decode(raw)
    if kind in ("csv", "tsv"):
        return [s for s in [read_csv(filename, text)] if s]
    if kind == "json":
        return read_json(filename, text)
    return [text_source(filename, text)]


def read_paste(text):
    """Pasted data may be JSON, a table copied from a spreadsheet, or plain text."""
    if text.lstrip()[:1] in "[{":
        try:
            return read_json("Pasted data", text)
        except ValueError:
            pass
    lines = [line for line in text.strip().splitlines() if line.strip()]
    for mark, least in (("\t", 1), (",", 2)):
        counts = {line.count(mark) for line in lines}
        if len(lines) > 2 and len(counts) == 1 and min(counts) >= least:
            return [s for s in [read_csv("Pasted table", text.strip())] if s]
    return [text_source("Pasted text", text)]


def decode(raw):
    for encoding in ("utf-8-sig", "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def read_csv(name, text):
    try:
        dialect = csv.Sniffer().sniff(text[:5000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return table_source(name, list(csv.reader(io.StringIO(text), dialect)))


def read_json(name, text):
    data = json.loads(text)
    if isinstance(data, list) and data and all(isinstance(x, dict) for x in data):
        return [dict_table(name, data)]
    if isinstance(data, dict):
        tables = {k: v for k, v in data.items() if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)}
        if tables:
            return [dict_table(f"{name}, {k}", v) for k, v in tables.items()]
    return [text_source(name, json.dumps(data, indent=1, ensure_ascii=False))]


def dict_table(name, items):
    columns = list(dict.fromkeys(k for item in items for k in item))
    cell = lambda v: "; ".join(map(str, v)) if isinstance(v, list) and not any(isinstance(x, (dict, list)) for x in v) else (
        json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
    return table_source(name, [columns] + [[cell(item.get(c)) for c in columns] for item in items])


def table_source(name, rows):
    rows = [["" if c is None else str(c).strip() for c in r] for r in rows]
    rows = [r for r in rows if any(r)]
    if len(rows) < 2:
        return None
    header, seen = [], set()
    for i, title in enumerate(rows[0]):
        title = title or f"column {i + 1}"
        while title in seen:
            title += " 2"
        seen.add(title)
        header.append(title)
    body = [dict(zip(header, r + [""] * (len(header) - len(r)))) for r in rows[1 : MAX_ROWS + 1]]
    note = f"Only the first {MAX_ROWS} of {len(rows) - 1} rows are used." if len(rows) - 1 > MAX_ROWS else ""
    return {"id": uuid.uuid4().hex[:8], "name": name, "kind": "table", "columns": header, "rows": body, "note": note}


def text_source(name, text):
    text = text.replace("\r\n", "\n").replace("\x00", "").strip()
    return {"id": uuid.uuid4().hex[:8], "name": name, "kind": "text", "text": text, "note": ""}


def chunk_text(text):
    """Cut on paragraphs, then sentences, so no chunk is longer than CHUNK_SIZE."""
    pieces = []
    for para in re.split(r"\n\s*\n", text):
        if len(para) <= CHUNK_SIZE:
            pieces.append(para.strip())
            continue
        for sentence in re.split(r"(?<=[.!?])\s+|\n", para):
            pieces += [sentence[i : i + CHUNK_SIZE] for i in range(0, len(sentence), CHUNK_SIZE)]
    chunks, now = [], ""
    for piece in filter(None, pieces):
        if now and len(now) + len(piece) + 2 > CHUNK_SIZE:
            chunks.append(now)
            now = ""
        now = f"{now}\n\n{piece}" if now else piece
    return [{"id": chunk_id(c), "text": c} for c in chunks + ([now] if now else [])]


def chunk_id(text):
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def passages(text, size=700):
    """Smaller pieces for search. Small embedding models only read the first few hundred words."""
    out, now = [], ""
    for s in re.split(r"(?<=[.!?])\s+|\n+", text):
        for part in [s[i : i + size] for i in range(0, len(s), size)]:
            if now and len(now) + len(part) + 1 > size:
                out.append(now)
                now = ""
            now = f"{now} {part}".strip()
    return out + ([now] if now else [])
