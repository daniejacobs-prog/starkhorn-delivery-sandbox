"""Incremental mailbox sync using Graph delta queries, one delta link per folder."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from .classify import resolve_customer, is_noise
from .config import Config
from .db import index_text, now_iso
from .graph import GraphClient, GraphError

SELECT = ",".join([
    "id", "subject", "from", "toRecipients", "ccRecipients", "receivedDateTime",
    "sentDateTime", "body", "conversationId", "internetMessageId", "webLink",
    "hasAttachments", "importance", "parentFolderId",
])


def _addr(r: dict | None) -> tuple[str, str]:
    ea = (r or {}).get("emailAddress") or {}
    return (ea.get("address") or "").strip(), (ea.get("name") or "").strip()


def _clean_body(text: str, limit: int) -> tuple[str, bool]:
    lines = [ln.rstrip() for ln in (text or "").replace("\r\n", "\n").split("\n")]
    out, blank = [], 0
    for ln in lines:
        blank = blank + 1 if not ln.strip() else 0
        if blank <= 1:
            out.append(ln)
    body = "\n".join(out).strip()
    if len(body) > limit:
        return body[:limit], True
    return body, False


def upsert_message(conn: sqlite3.Connection, cfg: Config, folder: dict, m: dict[str, Any]) -> None:
    from_addr, from_name = _addr(m.get("from"))
    to = [_addr(r)[0] for r in m.get("toRecipients") or []]
    cc = [_addr(r)[0] for r in m.get("ccRecipients") or []]
    body, truncated = _clean_body((m.get("body") or {}).get("content", ""), cfg.max_body_chars)
    is_from_me = int(from_addr.lower() in cfg.my_addresses_lower)
    customer, source = resolve_customer(cfg, folder, from_addr, to + cc)
    priority = int(is_priority_folder(cfg, folder))
    has_att = int(bool(m.get("hasAttachments")))
    noise = is_noise(cfg, from_addr)
    existing = conn.execute(
        "SELECT extraction_status FROM messages WHERE id = ?", (m["id"],)
    ).fetchone()
    status = existing["extraction_status"] if existing else ("noise" if noise else "pending")
    conn.execute(
        """
        INSERT INTO messages (id, folder_id, conversation_id, internet_message_id, subject,
            from_address, from_name, to_addresses, cc_addresses, received_at, sent_at,
            body_text, body_truncated, web_link, has_attachments, importance, is_from_me,
            deleted, customer, customer_source, is_noise, category, extraction_status, updated_at,
            is_priority, attachments_status)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
            folder_id=excluded.folder_id, subject=excluded.subject, body_text=excluded.body_text,
            body_truncated=excluded.body_truncated, web_link=excluded.web_link, deleted=0,
            is_priority=excluded.is_priority, has_attachments=excluded.has_attachments,
            attachments_status=CASE WHEN messages.attachments_status='done' THEN 'done'
                                    ELSE excluded.attachments_status END,
            customer=CASE WHEN messages.customer_source='model' AND excluded.customer_source='none'
                          THEN messages.customer ELSE excluded.customer END,
            customer_source=CASE WHEN messages.customer_source='model' AND excluded.customer_source='none'
                          THEN messages.customer_source ELSE excluded.customer_source END,
            updated_at=excluded.updated_at
        """,
        (
            m["id"], folder["id"], m.get("conversationId"), m.get("internetMessageId"),
            m.get("subject") or "", from_addr, from_name, json.dumps(to), json.dumps(cc),
            m.get("receivedDateTime"), m.get("sentDateTime"), body, int(truncated),
            m.get("webLink"), has_att, m.get("importance"),
            is_from_me, customer, source, int(noise), "Notification" if noise else None,
            status, now_iso(), priority, "pending" if has_att else "none",
        ),
    )
    index_text(conn, "message", m["id"], m["id"], m.get("subject") or "",
               f"{from_name} {from_addr}\n{body}")


def is_priority_folder(cfg: Config, folder: dict) -> bool:
    names = {n.lower() for n in cfg.priority_folders}
    return any(part.lower() in names for part in folder.get("path", "").split("/"))


def _excluded(cfg: Config, folder: dict) -> bool:
    names = {n.lower() for n in cfg.exclude_folders}
    return any(part.lower() in names for part in folder["path"].split("/"))


def sync_folder(conn: sqlite3.Connection, cfg: Config, client: GraphClient, folder: dict,
                full: bool = False) -> dict[str, int]:
    row = conn.execute("SELECT delta_link FROM folders WHERE id = ?", (folder["id"],)).fetchone()
    delta_link = None if full or not row else row["delta_link"]
    counts = {"upserted": 0, "removed": 0}

    if delta_link:
        url, params = delta_link, None
    else:
        url = f"/me/mailFolders/{folder['id']}/messages/delta"
        params = {"$select": SELECT}
        if cfg.backfill_days > 0:
            since = datetime.now(timezone.utc) - timedelta(days=cfg.backfill_days)
            params["$filter"] = f"receivedDateTime ge {since.strftime('%Y-%m-%dT%H:%M:%SZ')}"

    try:
        page = client.get(url, params)
    except GraphError as exc:
        if delta_link and exc.status in (400, 404, 410):  # expired sync state: start again
            return sync_folder(conn, cfg, client, folder, full=True)
        raise

    while True:
        for m in page.get("value", []):
            if "@removed" in m:
                # Only mark deleted if it still lives in this folder; a move re-adds it elsewhere.
                cur = conn.execute(
                    "UPDATE messages SET deleted = 1, updated_at = ? WHERE id = ? AND folder_id = ?",
                    (now_iso(), m["id"], folder["id"]),
                )
                counts["removed"] += cur.rowcount
            else:
                upsert_message(conn, cfg, folder, m)
                counts["upserted"] += 1
        conn.commit()
        if page.get("@odata.nextLink"):
            page = client.get(page["@odata.nextLink"])
            continue
        new_link = page.get("@odata.deltaLink")
        conn.execute(
            """INSERT INTO folders(id, display_name, path, delta_link, last_sync) VALUES (?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET display_name=excluded.display_name, path=excluded.path,
               delta_link=excluded.delta_link, last_sync=excluded.last_sync""",
            (folder["id"], folder["displayName"], folder["path"], new_link, now_iso()),
        )
        conn.commit()
        return counts


def sync_all(conn: sqlite3.Connection, cfg: Config, client: GraphClient,
             full: bool = False, log=print) -> dict[str, int]:
    totals = {"folders": 0, "upserted": 0, "removed": 0}
    folders = [f for f in client.list_folders() if not _excluded(cfg, f)]
    folders.sort(key=lambda f: not is_priority_folder(cfg, f))  # priority folders first
    for folder in folders:
        if _excluded(cfg, folder):
            continue
        c = sync_folder(conn, cfg, client, folder, full=full)
        totals["folders"] += 1
        totals["upserted"] += c["upserted"]
        totals["removed"] += c["removed"]
        if c["upserted"] or c["removed"]:
            log(f"  {folder['path']}: {c['upserted']} new or changed, {c['removed']} removed")
    return totals
