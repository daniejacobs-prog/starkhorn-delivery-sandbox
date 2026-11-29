"""Mailbox and calendar sync.

Mail: one Graph delta query per folder. Every page is committed together with
its continuation link, so an interrupted first sync resumes where it stopped.
A full pass bumps the folder's generation; anything not seen by the end of a
full pass has been deleted. Failures are recorded per folder and do not stop
the other folders.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from .classify import is_noise, resolve_customer
from .config import Config
from .db import index_text, now_iso
from .graph import GraphError

SELECT = ",".join(
    [
        "id",
        "subject",
        "from",
        "toRecipients",
        "ccRecipients",
        "receivedDateTime",
        "sentDateTime",
        "body",
        "uniqueBody",
        "conversationId",
        "internetMessageId",
        "webLink",
        "hasAttachments",
        "importance",
    ]
)

# Lines that start quoted history in Outlook, Gmail and Apple Mail replies.
_QUOTE_START = re.compile(
    r"^(?:-{2,}\s*Original Message\s*-{2,}|_{10,}|On .{5,200}wrote:\s*$|"
    r"(?:From|De|Von|Van):\s.+\n(?:.*\n){0,3}?(?:Sent|Date|Envoyé|Gesendet|Verzonden):\s)",
    re.IGNORECASE | re.MULTILINE,
)


def strip_quoted(text: str) -> str:
    """Fallback when Graph gives no uniqueBody: keep the text above the first quote marker."""
    m = _QUOTE_START.search(text or "")
    return (text[: m.start()] if m else text or "").strip()


def _addr(r: dict | None) -> tuple[str, str]:
    ea = (r or {}).get("emailAddress") or {}
    return (ea.get("address") or "").strip(), (ea.get("name") or "").strip()


def _tidy(text: str) -> str:
    out, blank = [], 0
    for ln in (text or "").replace("\r\n", "\n").split("\n"):
        ln = ln.rstrip()
        blank = blank + 1 if not ln.strip() else 0
        if blank <= 1:
            out.append(ln)
    return "\n".join(out).strip()


def is_priority_folder(cfg: Config, folder: dict) -> bool:
    names = {n.lower() for n in cfg.priority_folders}
    return any(part.lower() in names for part in folder.get("path", "").split("/"))


def _excluded(cfg: Config, folder: dict) -> bool:
    names = {n.lower() for n in cfg.exclude_folders}
    return any(part.lower() in names for part in folder["path"].split("/"))


def upsert_message(conn: sqlite3.Connection, cfg: Config, folder: dict, m: dict[str, Any], generation: int = 0) -> None:
    from_addr, from_name = _addr(m.get("from"))
    to = [_addr(r)[0] for r in m.get("toRecipients") or []]
    cc = [_addr(r)[0] for r in m.get("ccRecipients") or []]
    body = _tidy((m.get("body") or {}).get("content", ""))
    unique = m.get("uniqueBody")
    unique_text = _tidy(unique.get("content", "")) if isinstance(unique, dict) else strip_quoted(body)
    customer, source = resolve_customer(cfg, folder, from_addr, to + cc)
    noise = int(is_noise(cfg, from_addr))
    # Graph reports hasAttachments=false when the only attachments are inline images (pasted
    # screenshots); the text body still shows them as [cid:...], so those are fetched too.
    has_att = int(bool(m.get("hasAttachments")) or "[cid:" in body)
    conn.execute(
        """
        INSERT INTO messages (id, folder_id, conversation_id, internet_message_id, subject,
            from_address, from_name, to_addresses, cc_addresses, received_at, sent_at, body_text,
            unique_body, web_link, has_attachments, attachments_status, importance, is_from_me,
            is_priority, is_noise, deleted, seen_gen, customer, customer_source, category,
            extraction_status, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
            folder_id=excluded.folder_id, conversation_id=excluded.conversation_id,
            internet_message_id=excluded.internet_message_id, subject=excluded.subject,
            from_address=excluded.from_address, from_name=excluded.from_name,
            to_addresses=excluded.to_addresses, cc_addresses=excluded.cc_addresses,
            body_text=excluded.body_text, unique_body=excluded.unique_body,
            web_link=excluded.web_link, has_attachments=excluded.has_attachments,
            attachments_status=CASE WHEN messages.attachments_status IN ('done','failed')
                               THEN messages.attachments_status ELSE excluded.attachments_status END,
            is_from_me=excluded.is_from_me, is_priority=excluded.is_priority,
            is_noise=excluded.is_noise, deleted=0, seen_gen=excluded.seen_gen,
            customer=CASE WHEN messages.customer_source='model' AND excluded.customer_source='none'
                          THEN messages.customer ELSE excluded.customer END,
            customer_source=CASE WHEN messages.customer_source='model' AND excluded.customer_source='none'
                          THEN messages.customer_source ELSE excluded.customer_source END,
            updated_at=excluded.updated_at
        """,
        (
            m["id"],
            folder["id"],
            m.get("conversationId"),
            m.get("internetMessageId"),
            m.get("subject") or "",
            from_addr,
            from_name,
            json.dumps(to),
            json.dumps(cc),
            m.get("receivedDateTime"),
            m.get("sentDateTime"),
            body,
            unique_text,
            m.get("webLink"),
            has_att,
            "pending" if has_att else "none",
            m.get("importance"),
            int(from_addr.lower() in cfg.my_addresses_lower),
            int(is_priority_folder(cfg, folder)),
            noise,
            generation,
            customer,
            source,
            "Notification" if noise else None,
            "noise" if noise else "pending",
            now_iso(),
        ),
    )
    index_text(
        conn,
        "message",
        m["id"],
        m["id"],
        m.get("subject") or "",
        f"{from_name} {from_addr} {' '.join(to + cc)}\n{body}",
    )


def _save_folder(conn, folder, **fields) -> None:
    conn.execute(
        """INSERT INTO folders(id, display_name, path) VALUES (?,?,?)
           ON CONFLICT(id) DO UPDATE SET display_name=excluded.display_name, path=excluded.path""",
        (folder["id"], folder["displayName"], folder["path"]),
    )
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE folders SET {sets} WHERE id = ?", [*fields.values(), folder["id"]])


def _start_full_pass(conn, cfg: Config, folder: dict) -> tuple[str, dict | None, int]:
    row = conn.execute("SELECT generation FROM folders WHERE id = ?", (folder["id"],)).fetchone()
    gen = (row["generation"] if row else 0) + 1
    _save_folder(conn, folder, generation=gen, full_pass=1, page_link=None, delta_link=None)
    conn.commit()
    params = {"$select": SELECT}
    if cfg.backfill_days > 0:
        since = datetime.now(UTC) - timedelta(days=cfg.backfill_days)
        params["$filter"] = f"receivedDateTime ge {since.strftime('%Y-%m-%dT%H:%M:%SZ')}"
    return f"/me/mailFolders/{folder['id']}/messages/delta", params, gen


def sync_folder(conn: sqlite3.Connection, cfg: Config, client, folder: dict) -> dict[str, int]:
    _save_folder(conn, folder, is_priority=int(is_priority_folder(cfg, folder)))
    row = conn.execute("SELECT * FROM folders WHERE id = ?", (folder["id"],)).fetchone()
    counts = {"upserted": 0, "removed": 0}
    gen = row["generation"] or 0
    if row["page_link"]:
        url, params = row["page_link"], None  # resume an interrupted pass
    elif row["delta_link"]:
        url, params = row["delta_link"], None  # incremental
    else:
        url, params, gen = _start_full_pass(conn, cfg, folder)

    restarted = False
    while True:
        try:
            page = client.get(url, params)
        except GraphError as exc:
            # Expired or invalid sync state: start a fresh full pass, once.
            if exc.status in (400, 404, 410) and not restarted and params is None:
                restarted = True
                url, params, gen = _start_full_pass(conn, cfg, folder)
                continue
            raise
        params = None
        for m in page.get("value", []):
            if "@removed" in m:
                cur = conn.execute(
                    "UPDATE messages SET deleted = 1, updated_at = ? WHERE id = ? AND folder_id = ?",
                    (now_iso(), m["id"], folder["id"]),
                )
                counts["removed"] += cur.rowcount
            else:
                upsert_message(conn, cfg, folder, m, gen)
                counts["upserted"] += 1
        if page.get("@odata.nextLink"):
            url = page["@odata.nextLink"]
            _save_folder(conn, folder, page_link=url)
            conn.commit()
            continue
        full = conn.execute("SELECT full_pass FROM folders WHERE id = ?", (folder["id"],)).fetchone()[0]
        if full and cfg.backfill_days == 0:  # unseen after a complete full pass: deleted
            # (with a date window, older mail is outside the pass, not deleted)
            cur = conn.execute(
                "UPDATE messages SET deleted = 1, updated_at = ? WHERE folder_id = ? AND seen_gen < ? AND deleted = 0",
                (now_iso(), folder["id"], gen),
            )
            counts["removed"] += cur.rowcount
        _save_folder(
            conn,
            folder,
            delta_link=page.get("@odata.deltaLink"),
            page_link=None,
            full_pass=0,
            last_sync=now_iso(),
            last_error=None,
        )
        conn.commit()
        return counts


def sync_mail(conn: sqlite3.Connection, cfg: Config, client, log=print) -> dict[str, int]:
    totals = {"folders": 0, "upserted": 0, "removed": 0, "failed": 0}
    listed = client.list_folders()
    folders = [f for f in listed if not _excluded(cfg, f)]
    folders.sort(key=lambda f: not is_priority_folder(cfg, f))  # priority folders first

    # Folders that no longer exist (or are now excluded): their mail is gone from the index.
    keep = {f["id"] for f in folders}
    for r in conn.execute("SELECT id FROM folders").fetchall():
        if r["id"] not in keep:
            conn.execute("UPDATE messages SET deleted = 1 WHERE folder_id = ?", (r["id"],))
            conn.execute("DELETE FROM folders WHERE id = ?", (r["id"],))
    conn.commit()

    for folder in folders:
        try:
            c = sync_folder(conn, cfg, client, folder)
        except Exception as exc:  # record and carry on with the next folder
            conn.rollback()
            _save_folder(conn, folder, last_error=f"{type(exc).__name__}: {exc}"[:300])
            conn.commit()
            totals["failed"] += 1
            log(f"  {folder['path']}: failed ({exc})")
            continue
        totals["folders"] += 1
        totals["upserted"] += c["upserted"]
        totals["removed"] += c["removed"]
        if c["upserted"] or c["removed"]:
            log(f"  {folder['path']}: {c['upserted']} new or changed, {c['removed']} removed")
    return totals


def sync_calendar(conn: sqlite3.Connection, cfg: Config, client) -> int:
    now = datetime.now(UTC)
    start = (now - timedelta(days=cfg.calendar_days_back)).strftime("%Y-%m-%dT%H:%M:%SZ")
    end = (now + timedelta(days=cfg.calendar_days_ahead)).strftime("%Y-%m-%dT%H:%M:%SZ")
    events = client.calendar_view(start, end)
    conn.execute("DELETE FROM events WHERE start_at >= ? AND start_at <= ?", (start[:19], end[:19]))
    for e in events:
        attendees = [((a.get("emailAddress") or {}).get("address") or "") for a in e.get("attendees") or []]
        organizer = _addr(e.get("organizer"))[0]
        customer, _ = resolve_customer(cfg, {"path": ""}, organizer, attendees)
        conn.execute(
            """INSERT OR REPLACE INTO events(id, subject, start_at, end_at, location, organizer,
                   attendees, customer, web_link, is_cancelled) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                e["id"],
                e.get("subject"),
                (e.get("start") or {}).get("dateTime"),
                (e.get("end") or {}).get("dateTime"),
                (e.get("location") or {}).get("displayName"),
                organizer,
                json.dumps(attendees),
                customer,
                e.get("webLink"),
                int(bool(e.get("isCancelled"))),
            ),
        )
    conn.commit()
    return len(events)
