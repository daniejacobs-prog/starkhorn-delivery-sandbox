"""Attachment ingestion: download, de-duplicate, extract text locally.

Text is extracted on the Mac for every format we can parse, so the model sees
plain text (cheap) rather than whole files. Images and PDFs with no text layer
(scans) are flagged 'native' and sent to Claude as image/document blocks.
Inline images (signature logos and the like) are recorded but not analysed.
"""

from __future__ import annotations

import base64
import csv
import email
import email.policy
import hashlib
import io
import sqlite3
from pathlib import Path

from .config import Config, data_dir
from .db import now_iso

TEXT_TYPES = {".txt", ".csv", ".tsv", ".md", ".json", ".xml", ".log", ".html", ".htm", ".ics", ".vcf"}
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp"}
NATIVE_IMAGE_MAX = 5 * 1024 * 1024        # Claude image input limit
NATIVE_PDF_MAX = 32 * 1024 * 1024         # Claude PDF request limit
MIN_IMAGE_BYTES = 15 * 1024               # smaller images are almost always logos or icons
MAX_SHEET_ROWS = 2000                     # per sheet kept locally; model sees the configured cap


def _ext(name: str) -> str:
    return Path(name or "").suffix.lower()


def _store_dir() -> Path:
    d = data_dir() / "attachments"
    d.mkdir(exist_ok=True)
    try:
        d.chmod(0o700)
    except OSError:
        pass
    return d


def _save(raw: bytes, sha: str) -> Path:
    path = _store_dir() / sha
    if not path.exists():
        path.write_bytes(raw)
        path.chmod(0o600)
    return path


# ---------- text extractors (each returns text or raises) ----------

def _pdf(raw: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(raw))
    return "\n\n".join(f"[Page {i + 1}]\n{(p.extract_text() or '').strip()}"
                       for i, p in enumerate(reader.pages)).strip()


def _docx(raw: bytes) -> str:
    import docx
    d = docx.Document(io.BytesIO(raw))
    parts = [p.text for p in d.paragraphs if p.text.strip()]
    for t in d.tables:
        for row in t.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(parts)


def _xlsx(raw: bytes) -> str:
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        out.append(f"[Sheet: {ws.title}]")
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i >= MAX_SHEET_ROWS:
                out.append(f"[... further rows not extracted; sheet has more than {MAX_SHEET_ROWS} rows]")
                break
            if any(v is not None for v in row):
                out.append(",".join("" if v is None else str(v) for v in row))
    return "\n".join(out)


def _pptx(raw: bytes) -> str:
    from pptx import Presentation
    prs = Presentation(io.BytesIO(raw))
    out = []
    for i, slide in enumerate(prs.slides, 1):
        texts = [sh.text_frame.text for sh in slide.shapes if getattr(sh, "has_text_frame", False)]
        out.append(f"[Slide {i}]\n" + "\n".join(t for t in texts if t.strip()))
    return "\n\n".join(out)


def _text(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _eml(raw: bytes) -> str:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    body = msg.get_body(preferencelist=("plain", "html"))
    content = body.get_content() if body else ""
    return (f"From: {msg['from']}\nTo: {msg['to']}\nDate: {msg['date']}\n"
            f"Subject: {msg['subject']}\n\n{content}")


EXTRACTORS = {".pdf": _pdf, ".docx": _docx, ".docm": _docx, ".xlsx": _xlsx, ".xlsm": _xlsx,
              ".pptx": _pptx, ".eml": _eml}


def extract_text(name: str, content_type: str, raw: bytes) -> tuple[str, str]:
    """Returns (status, text). status: extracted | native | unsupported | error."""
    ext = _ext(name)
    try:
        if ext in EXTRACTORS:
            text = EXTRACTORS[ext](raw)
            if ext == ".pdf" and len(text.replace("[Page", "").strip()) < 50 * max(1, text.count("[Page")):
                # No real text layer: a scan. Let the model read it directly if it fits.
                return ("native", text) if len(raw) <= NATIVE_PDF_MAX else ("unsupported", text)
            return "extracted", text
        if ext in TEXT_TYPES or (content_type or "").startswith("text/"):
            return "extracted", _text(raw)
        if ext in IMAGE_TYPES:
            if len(raw) < MIN_IMAGE_BYTES:
                return "skipped_small_image", ""
            return ("native", "") if len(raw) <= NATIVE_IMAGE_MAX else ("unsupported", "")
        return "unsupported", ""
    except Exception as exc:  # corrupt or password-protected files
        return "error", f"{type(exc).__name__}: {exc}"[:300]


# ---------- ingestion from Graph ----------

def _item_to_text(item: dict) -> str:
    frm = ((item.get("from") or {}).get("emailAddress") or {})
    return (f"From: {frm.get('name', '')} <{frm.get('address', '')}>\n"
            f"Sent: {item.get('sentDateTime', '')}\nSubject: {item.get('subject', '')}\n\n"
            f"{(item.get('body') or {}).get('content', '')}")


def ingest_for_message(conn: sqlite3.Connection, cfg: Config, client, message_id: str) -> int:
    """Download and extract every attachment of one message. Returns the number stored."""
    stored = 0
    for a in client.paged(f"/me/messages/{message_id}/attachments"):
        kind = a.get("@odata.type", "").rsplit(".", 1)[-1]
        name = a.get("name") or "(unnamed)"
        ctype = a.get("contentType") or ""
        inline = bool(a.get("isInline"))
        sha, path, status, text = None, None, "unsupported", ""

        if kind == "fileAttachment":
            b64 = a.get("contentBytes")
            raw = base64.b64decode(b64) if b64 else client.get_bytes(
                f"/me/messages/{message_id}/attachments/{a['id']}/$value")
            sha = hashlib.sha256(raw).hexdigest()
            if cfg.store_attachment_files:
                path = str(_save(raw, sha))
            prior = conn.execute(
                "SELECT status, text FROM attachments WHERE sha256 = ? AND status != 'error' LIMIT 1", (sha,)
            ).fetchone()
            if inline and _ext(name) in IMAGE_TYPES:
                status = "skipped_inline"
            elif prior:
                status, text = prior["status"], prior["text"]
            else:
                status, text = extract_text(name, ctype, raw)
            if status == "native" and not cfg.store_attachment_files:
                path = str(_save(raw, sha))  # needed later to send the file to the model
        elif kind == "itemAttachment":
            full = client.get(f"/me/messages/{message_id}/attachments/{a['id']}",
                              {"$expand": "microsoft.graph.itemattachment/item"})
            text = _item_to_text(full.get("item") or {})
            sha = hashlib.sha256(text.encode()).hexdigest()
            status = "extracted"
        elif kind == "referenceAttachment":
            status = "reference_link"  # a cloud file link; Mail.Read cannot open it
            text = a.get("sourceUrl", "") or ""

        conn.execute(
            """INSERT INTO attachments (id, message_id, name, content_type, size, is_inline, kind,
                   sha256, path, status, text, text_chars, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET status=excluded.status, text=excluded.text,
                   text_chars=excluded.text_chars, path=excluded.path""",
            (a["id"], message_id, name, ctype, a.get("size"), int(inline), kind, sha, path,
             status, text, len(text or ""), now_iso()),
        )
        stored += 1
    conn.execute("UPDATE messages SET attachments_status='done' WHERE id = ?", (message_id,))
    return stored


def ingest_pending(conn: sqlite3.Connection, cfg: Config, client, log=print) -> dict:
    """Ingest attachments for every message that has them and has not been done yet.
    Priority folders first."""
    rows = conn.execute(
        """SELECT id FROM messages WHERE has_attachments = 1 AND attachments_status = 'pending'
           AND deleted = 0 ORDER BY is_priority DESC, received_at DESC"""
    ).fetchall()
    stats = {"messages": 0, "attachments": 0, "errors": 0}
    for i, r in enumerate(rows, 1):
        try:
            stats["attachments"] += ingest_for_message(conn, cfg, client, r["id"])
            stats["messages"] += 1
        except Exception as exc:  # keep going; record and retry next run
            stats["errors"] += 1
            conn.execute("UPDATE messages SET attachments_error = ? WHERE id = ?",
                         (f"{type(exc).__name__}: {exc}"[:300], r["id"]))
        if i % 25 == 0:
            conn.commit()
            log(f"  attachments: {i}/{len(rows)} emails")
    conn.commit()
    return stats


def load_for_message(conn: sqlite3.Connection, message_id: str):
    return conn.execute(
        "SELECT * FROM attachments WHERE message_id = ? ORDER BY name", (message_id,)
    ).fetchall()
