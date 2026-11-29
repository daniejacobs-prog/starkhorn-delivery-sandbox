"""Attachment ingestion: download, de-duplicate by content hash, extract text locally.

- Text formats are parsed on the Mac (cheap); the model sees plain text.
- Large tables (Excel, CSV) reach the model as a profile: sheets, headers, row
  counts, value counts for low-variety columns, and the first rows. The full
  text is kept locally and is searchable.
- Images and scanned PDFs (no text layer) are kept and sent to the model as
  image or document blocks.
- Small inline images (signature logos) are recorded, not analysed. Large inline
  images are usually pasted screenshots and are analysed like any other image.
- Parsing runs in a separate process with a time limit, so a malformed or
  hostile file cannot hang or crash the run.
"""

from __future__ import annotations

import base64
import csv
import email
import email.policy
import hashlib
import io
import multiprocessing as mp
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from .config import Config, data_dir
from .db import index_text, now_iso

TEXT_TYPES = {".txt", ".md", ".json", ".xml", ".log", ".html", ".htm", ".ics", ".vcf"}
TABLE_TYPES = {".csv", ".tsv"}
TEXTUTIL_TYPES = {".doc", ".rtf", ".odt", ".rtfd", ".wordml", ".webarchive"}
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp"}
NATIVE_IMAGE_MAX = 5 * 1024 * 1024
NATIVE_PDF_MAX = 32 * 1024 * 1024
MIN_IMAGE_BYTES = 15 * 1024          # smaller images are nearly always logos or icons
INLINE_SCREENSHOT_BYTES = 60 * 1024  # inline images at least this big are usually pasted screenshots
MAX_PARSE_BYTES = 60 * 1024 * 1024
PARSE_TIMEOUT = 90
MAX_ATTEMPTS = 3


def _ext(name: str) -> str:
    return Path(name or "").suffix.lower()


def _store(raw: bytes, sha: str, ext: str) -> str:
    d = data_dir() / "attachments"
    d.mkdir(exist_ok=True)
    d.chmod(0o700)
    path = d / f"{sha}{ext}"
    if not path.exists():
        path.write_bytes(raw)
        path.chmod(0o600)
    return str(path)


# ---------- parsers (run in a child process) ----------

def _rows_profile(sheets: list[tuple[str, list[list[str]]]], head: int = 20) -> tuple[str, str]:
    """Full text for search, plus a compact profile for the model."""
    full, prof = [], []
    for title, rows in sheets:
        rows = [r for r in rows if any(c.strip() for c in r)]
        full.append(f"[Sheet: {title}]\n" + "\n".join(",".join(r) for r in rows))
        if not rows:
            continue
        header, body = rows[0], rows[1:]
        prof.append(f"[Sheet: {title}] {len(body)} data rows, {len(header)} columns")
        prof.append("Columns: " + " | ".join(header))
        for i, col in enumerate(header):
            values = [r[i] for r in body if i < len(r) and r[i].strip()]
            counts = Counter(values)
            if values and len(counts) <= 12:
                prof.append(f"  {col or f'column {i + 1}'}: " +
                            ", ".join(f"{v} ({n})" for v, n in counts.most_common()))
        prof.append(f"First {min(head, len(body))} rows:")
        prof.extend(",".join(r) for r in body[:head])
    return "\n".join(full), "\n".join(prof)


def _parse(ext: str, raw: bytes) -> tuple[str, str, str]:
    """Returns (status, text, profile)."""
    if ext == ".pdf":
        from pypdf import PdfReader
        pages = PdfReader(io.BytesIO(raw)).pages
        text = "\n\n".join(f"[Page {i + 1}]\n{(p.extract_text() or '').strip()}" for i, p in enumerate(pages))
        words = sum(len((p.extract_text() or "").split()) for p in pages)
        if words < 20 * max(1, len(pages)):  # no real text layer: a scan
            return ("native" if len(raw) <= NATIVE_PDF_MAX else "too_large"), text, ""
        return "extracted", text, ""
    if ext in (".docx", ".docm"):
        import docx
        d = docx.Document(io.BytesIO(raw))
        parts = [p.text for p in d.paragraphs if p.text.strip()]
        for t in d.tables:
            parts.extend(" | ".join(c.text.strip() for c in row.cells) for row in t.rows)
        return "extracted", "\n".join(parts), ""
    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        sheets = [(ws.title, [["" if v is None else str(v) for v in row]
                              for row in ws.iter_rows(values_only=True)]) for ws in wb.worksheets]
        text, profile = _rows_profile(sheets)
        return "extracted", text, profile
    if ext in TABLE_TYPES:
        decoded = _decode(raw)
        rows = list(csv.reader(io.StringIO(decoded), delimiter="\t" if ext == ".tsv" else ","))
        text, profile = _rows_profile([("data", rows)])
        return "extracted", text, profile
    if ext == ".pptx":
        from pptx import Presentation
        out = []
        for i, slide in enumerate(Presentation(io.BytesIO(raw)).slides, 1):
            texts = [sh.text_frame.text for sh in slide.shapes if getattr(sh, "has_text_frame", False)]
            out.append(f"[Slide {i}]\n" + "\n".join(t for t in texts if t.strip()))
        return "extracted", "\n\n".join(out), ""
    if ext == ".eml":
        msg = email.message_from_bytes(raw, policy=email.policy.default)
        body = msg.get_body(preferencelist=("plain", "html"))
        return "extracted", (f"From: {msg['from']}\nTo: {msg['to']}\nDate: {msg['date']}\n"
                             f"Subject: {msg['subject']}\n\n{body.get_content() if body else ''}"), ""
    if ext in TEXTUTIL_TYPES and sys.platform == "darwin" and shutil.which("textutil"):
        with tempfile.NamedTemporaryFile(suffix=ext) as fh:
            fh.write(raw)
            fh.flush()
            out = subprocess.run(["textutil", "-convert", "txt", "-stdout", fh.name],
                                 capture_output=True, timeout=60)
        return ("extracted", out.stdout.decode("utf-8", "replace"), "") if out.returncode == 0 \
            else ("error", out.stderr.decode()[:300], "")
    if ext in TEXT_TYPES:
        return "extracted", _decode(raw), ""
    return "unsupported", "", ""


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def _child(ext, raw, q):
    try:
        q.put(_parse(ext, raw))
    except Exception as exc:  # corrupt, encrypted or malformed
        q.put(("error", f"{type(exc).__name__}: {exc}"[:300], ""))


def extract(name: str, content_type: str, raw: bytes, isolate: bool = True) -> tuple[str, str, str]:
    """Classify and extract one file. Returns (status, text, profile)."""
    ext = _ext(name)
    if ext in IMAGE_TYPES:
        if len(raw) < MIN_IMAGE_BYTES:
            return "skipped_small_image", "", ""
        return ("native" if len(raw) <= NATIVE_IMAGE_MAX else "too_large"), "", ""
    if not ext and (content_type or "").startswith("text/"):
        ext = ".txt"
    if len(raw) > MAX_PARSE_BYTES:
        return "too_large", "", ""
    if not isolate:
        try:
            return _parse(ext, raw)
        except Exception as exc:
            return "error", f"{type(exc).__name__}: {exc}"[:300], ""
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    proc = ctx.Process(target=_child, args=(ext, raw, q), daemon=True)
    proc.start()
    try:
        result = q.get(timeout=PARSE_TIMEOUT)
    except Exception:
        result = ("error", f"parser timed out after {PARSE_TIMEOUT}s", "")
    proc.join(5)
    if proc.is_alive():
        proc.kill()
    return result


# ---------- ingestion from Graph ----------

def _item_to_text(item: dict) -> str:
    frm = ((item.get("from") or {}).get("emailAddress") or {})
    return (f"From: {frm.get('name', '')} <{frm.get('address', '')}>\n"
            f"Sent: {item.get('sentDateTime', '')}\nSubject: {item.get('subject', '')}\n\n"
            f"{(item.get('body') or {}).get('content', '')}")


def ingest_for_message(conn: sqlite3.Connection, cfg: Config, client, message_id: str,
                       isolate: bool = True) -> int:
    count = 0
    for a in client.paged(f"/me/messages/{message_id}/attachments"):
        kind = a.get("@odata.type", "").rsplit(".", 1)[-1]
        name = a.get("name") or "(unnamed)"
        ctype = a.get("contentType") or ""
        inline = bool(a.get("isInline"))
        sha = path = None
        status, text, profile, summary = "unsupported", "", "", None

        if kind == "fileAttachment":
            if inline and _ext(name) in IMAGE_TYPES and (a.get("size") or 0) < INLINE_SCREENSHOT_BYTES:
                status = "skipped_inline"
            else:
                b64 = a.get("contentBytes")
                raw = base64.b64decode(b64) if b64 else client.get_bytes(
                    f"/me/messages/{message_id}/attachments/{a['id']}/$value")
                sha = hashlib.sha256(raw).hexdigest()
                prior = conn.execute(
                    """SELECT status, text, profile, summary, path FROM attachments
                       WHERE sha256 = ? AND status NOT IN ('error') ORDER BY summary IS NULL LIMIT 1""",
                    (sha,)).fetchone()
                if prior:   # same file seen before: reuse, never re-parse or re-analyse
                    status, text, profile, summary, path = (prior["status"], prior["text"],
                                                            prior["profile"], prior["summary"], prior["path"])
                else:
                    status, text, profile = extract(name, ctype, raw, isolate)
                    if status == "native":
                        path = _store(raw, sha, _ext(name))
        elif kind == "itemAttachment":
            full = client.get(f"/me/messages/{message_id}/attachments/{a['id']}",
                              {"$expand": "microsoft.graph.itemattachment/item"})
            text = _item_to_text(full.get("item") or {})
            sha = hashlib.sha256(text.encode()).hexdigest()
            status = "extracted"
        elif kind == "referenceAttachment":
            status, text = "reference_link", a.get("sourceUrl", "") or ""

        conn.execute(
            """INSERT INTO attachments (id, message_id, name, content_type, size, is_inline, kind,
                   sha256, path, status, text, profile, summary, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET status=excluded.status, text=excluded.text,
                   profile=excluded.profile, path=excluded.path""",
            (a["id"], message_id, name, ctype, a.get("size"), int(inline), kind, sha, path,
             status, text, profile, summary, now_iso()),
        )
        if text:
            index_text(conn, "attachment", a["id"], message_id, name, text)
        count += 1
    conn.execute("UPDATE messages SET attachments_status='done', attachments_error=NULL WHERE id = ?",
                 (message_id,))
    return count


def ingest_pending(conn: sqlite3.Connection, cfg: Config, client, log=print, isolate: bool = True) -> dict:
    rows = conn.execute(
        """SELECT id, att_attempts FROM messages WHERE attachments_status = 'pending' AND deleted = 0
           ORDER BY is_priority DESC, received_at DESC"""
    ).fetchall()
    stats = {"messages": 0, "attachments": 0, "errors": 0}
    for i, r in enumerate(rows, 1):
        try:
            stats["attachments"] += ingest_for_message(conn, cfg, client, r["id"], isolate)
            stats["messages"] += 1
        except Exception as exc:   # record, retry next run, give up after MAX_ATTEMPTS
            conn.rollback()
            stats["errors"] += 1
            conn.execute(
                """UPDATE messages SET att_attempts = att_attempts + 1, attachments_error = ?,
                   attachments_status = CASE WHEN att_attempts + 1 >= ? THEN 'failed' ELSE 'pending' END
                   WHERE id = ?""", (f"{type(exc).__name__}: {exc}"[:300], MAX_ATTEMPTS, r["id"]))
        conn.commit()
        if i % 50 == 0:
            log(f"  attachments: {i}/{len(rows)} emails")
    return stats


def native_block(att: sqlite3.Row) -> dict | None:
    """An image or document content block for a file the model reads directly."""
    if att["status"] != "native" or not att["path"] or not Path(att["path"]).exists():
        return None
    data = base64.standard_b64encode(Path(att["path"]).read_bytes()).decode()
    ext = _ext(att["name"])
    if ext in IMAGE_TYPES:
        return {"type": "image", "source": {"type": "base64", "media_type": IMAGE_TYPES[ext], "data": data}}
    if ext == ".pdf":
        return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}}
    return None
