"""Model step: category, organisation, summary and action items for each email.

Uses Claude with structured output so every response is schema-valid JSON,
and server-side fallbacks so a policy decline on one model is retried on the
server-defined fallback instead of silently dropping the email.
"""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Literal

import anthropic
from pydantic import BaseModel, ValidationError

from .config import Config, anthropic_api_key
from .db import now_iso

CATEGORIES = [
    "Delivery", "Governance and reporting", "Commercial and finance", "Security and risk",
    "Supplier and vendor", "People and HR", "Sales and business development",
    "Administration", "Personal", "Notification",
]
ITEM_TYPES = ["my_action", "needs_reply", "assigned_to_others", "risk", "decision"]

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class Item(BaseModel):
    type: Literal["my_action", "needs_reply", "assigned_to_others", "risk", "decision"]
    title: str
    owner: str
    owner_is_me: bool
    due_date: str
    due_basis: Literal["stated", "inferred", "none"]
    priority: Literal["P1", "P2", "P3"]
    confidence: Literal["high", "medium", "low"]
    evidence: str
    suggested_message: str


class Extraction(BaseModel):
    category: str
    organisation: str
    summary: str
    items: list[Item]


SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["category", "organisation", "summary", "items"],
    "properties": {
        "category": {"type": "string", "enum": CATEGORIES},
        "organisation": {"type": "string", "description": "Customer or external organisation this email concerns; empty string if none or unclear."},
        "summary": {"type": "string", "description": "One sentence, at most 30 words."},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["type", "title", "owner", "owner_is_me", "due_date", "due_basis",
                             "priority", "confidence", "evidence", "suggested_message"],
                "properties": {
                    "type": {"type": "string", "enum": ITEM_TYPES},
                    "title": {"type": "string", "description": "Starts with a verb. At most 15 words."},
                    "owner": {"type": "string", "description": "Person responsible, or 'not stated'."},
                    "owner_is_me": {"type": "boolean"},
                    "due_date": {"type": "string", "description": "YYYY-MM-DD, or empty string if no date."},
                    "due_basis": {"type": "string", "enum": ["stated", "inferred", "none"]},
                    "priority": {"type": "string", "enum": ["P1", "P2", "P3"]},
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                    "evidence": {"type": "string", "description": "Quote of at most 25 words from the email."},
                    "suggested_message": {"type": "string", "description": "For needs_reply and assigned_to_others: a 2-3 sentence reply or chase. Otherwise empty string."},
                },
            },
        },
    },
}


def system_prompt(cfg: Config) -> str:
    customers = ", ".join(c.name for c in cfg.customers) or "none configured"
    return f"""You index the mailbox of {cfg.my_name}, a UK fractional and interim CIO.
His own addresses are: {", ".join(cfg.my_addresses)}. "Me" in your output means him.
Known customers: {customers}.

For the email you are given, return:
- category: the single best fit from the allowed list. Use "Notification" for automated mail with nothing to do.
- organisation: the customer or external organisation the email is about. Prefer a known customer name when it fits.
- summary: one plain sentence.
- items: every concrete action in the email, using these types:
  my_action = he must do something, or he promised something (including in mail he sent);
  needs_reply = someone asks him a question or for a decision and expects an answer;
  assigned_to_others = someone else must do something, including actions he delegated;
  risk = an issue, escalation, deadline exposure or blocked approval;
  decision = something agreed or decided.
  Return an empty list when there is nothing to do. Do not invent actions.

Rules:
- Every item must be supported by the email text; put the supporting quote in evidence.
- priority: P1 = due within 2 working days, an escalation, or an approval blocking others; P2 = due within about a week; P3 = otherwise.
- due_date: only from the email. Resolve relative dates ("tomorrow", "Friday") against the email's sent date and set due_basis "stated". If you infer a date, set "inferred". If none, empty string and "none".
- owner: a person's name where possible, otherwise "not stated".
- suggested_message: for needs_reply and assigned_to_others only. Direct, British English, open with "Morning," and sign off with his first name. No em dashes.
- Write in British English. Never use em dashes."""


def _user_content(row: sqlite3.Row) -> str:
    to = ", ".join(json.loads(row["to_addresses"] or "[]"))
    cc = ", ".join(json.loads(row["cc_addresses"] or "[]"))
    trunc = "\n[Body truncated for length]" if row["body_truncated"] else ""
    return (
        f"From: {row['from_name']} <{row['from_address']}>\n"
        f"To: {to}\nCc: {cc}\n"
        f"Sent: {row['sent_at']}\nReceived: {row['received_at']}\n"
        f"Subject: {row['subject']}\n"
        f"Customer resolved by rules: {row['customer'] or 'unknown'}\n\n"
        f"{row['body_text'] or ''}{trunc}"
    )


def make_client() -> anthropic.Anthropic:
    key = anthropic_api_key()
    return anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()


def extract_one(client, cfg: Config, row: sqlite3.Row) -> tuple[str, Extraction | None, str | None]:
    """Returns (status, extraction, error). status: done | refused | error."""
    try:
        resp = client.beta.messages.create(
            model=cfg.model,
            max_tokens=16000,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            output_config={"effort": cfg.effort,
                           "format": {"type": "json_schema", "schema": SCHEMA}},
            system=[{"type": "text", "text": system_prompt(cfg),
                     "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": _user_content(row)}],
        )
    except anthropic.RateLimitError as exc:
        return "pending", None, f"rate limited: {exc.message}"
    except anthropic.APIStatusError as exc:
        return "error", None, f"API {exc.status_code}: {exc.message}"
    except anthropic.APIConnectionError as exc:
        return "pending", None, f"connection: {exc}"

    if resp.stop_reason == "refusal":
        cat = getattr(resp.stop_details, "category", None) if resp.stop_details else None
        return "refused", None, f"declined ({cat})"
    if resp.stop_reason == "max_tokens":
        return "error", None, "response hit max_tokens"
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        return "done", Extraction.model_validate_json(text), None
    except ValidationError as exc:
        return "error", None, f"invalid output: {exc.errors()[:1]}"


INITIAL_STATUS = {
    "my_action": "todo", "needs_reply": "todo", "risk": "todo",
    "assigned_to_others": "waiting", "decision": "logged",
}


def store(conn: sqlite3.Connection, cfg: Config, row: sqlite3.Row, status: str,
          ext: Extraction | None, error: str | None) -> int:
    ts = now_iso()
    if status != "done" or ext is None:
        conn.execute(
            "UPDATE messages SET extraction_status=?, extraction_error=?, updated_at=? WHERE id=?",
            (status, error, ts, row["id"]),
        )
        return 0
    customer, source = row["customer"], row["customer_source"]
    if not customer and ext.organisation.strip():
        customer, source = ext.organisation.strip(), "model"
    category = ext.category if ext.category in CATEGORIES else "Administration"
    conn.execute(
        """UPDATE messages SET extraction_status='done', extraction_error=NULL, extracted_at=?,
           model=?, category=?, summary=?, customer=?, customer_source=?, updated_at=? WHERE id=?""",
        (ts, cfg.model, category, ext.summary, customer, source, ts, row["id"]),
    )
    for i, it in enumerate(ext.items):
        conn.execute(
            """INSERT INTO tasks (key, message_id, customer, category, type, title, owner, owner_is_me,
                   due_date, due_basis, priority, confidence, evidence, suggested_message, status,
                   status_source, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'auto',?,?)
               ON CONFLICT(key) DO NOTHING""",
            (f"{row['id']}#{i}", row["id"], customer, category, it.type, it.title.strip(),
             it.owner.strip(), int(it.owner_is_me), it.due_date or None, it.due_basis,
             it.priority, it.confidence, it.evidence, it.suggested_message or None,
             INITIAL_STATUS[it.type], ts, ts),
        )
    return len(ext.items)


def pending_rows(conn: sqlite3.Connection, since_days: int, limit: int | None):
    since = (datetime.now(timezone.utc) - timedelta(days=since_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    sql = ("SELECT * FROM messages WHERE extraction_status='pending' AND deleted=0 "
           "AND received_at >= ? ORDER BY received_at DESC")
    args: list = [since]
    if limit:
        sql += " LIMIT ?"
        args.append(limit)
    return conn.execute(sql, args).fetchall()


def estimate(cfg: Config, rows) -> dict:
    """Rough cost estimate: ~4 characters per token, ~600 output tokens per email."""
    sys_tokens = len(system_prompt(cfg)) / 4
    in_tokens = sum(len(_user_content(r)) / 4 + sys_tokens for r in rows)
    out_tokens = 600 * len(rows)
    usd = in_tokens / 1e6 * cfg.price_input_per_mtok + out_tokens / 1e6 * cfg.price_output_per_mtok
    return {"emails": len(rows), "input_tokens": int(in_tokens),
            "output_tokens": out_tokens, "usd": round(usd, 2)}


def run_extraction(conn: sqlite3.Connection, cfg: Config, since_days: int | None = None,
                   limit: int | None = None, client=None, log=print) -> dict:
    rows = pending_rows(conn, since_days if since_days is not None else cfg.extract_since_days, limit)
    if not rows:
        return {"processed": 0, "items": 0, "errors": 0, "refused": 0}
    client = client or make_client()
    stats = {"processed": 0, "items": 0, "errors": 0, "refused": 0}
    with ThreadPoolExecutor(max_workers=max(1, cfg.concurrency)) as pool:
        futures = {pool.submit(extract_one, client, cfg, r): r for r in rows}
        for fut in as_completed(futures):
            row = futures[fut]
            status, ext, err = fut.result()
            stats["items"] += store(conn, cfg, row, status, ext, err)
            stats["processed"] += 1
            stats["errors"] += status == "error"
            stats["refused"] += status == "refused"
            if stats["processed"] % 25 == 0:
                conn.commit()
                log(f"  {stats['processed']}/{len(rows)} emails processed")
    conn.commit()
    return stats
