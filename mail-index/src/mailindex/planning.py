"""Planning layer: priority score, Now/Next/Later horizon, escalation and auto-close.

Priority is computed locally and transparently, not by the model:

    score = business impact (1-3) + deadline pressure (0-3)
            + stakeholder importance (0-3) - dependency delay (0-1)

P1 >= 7, P2 >= 5, otherwise P3. Your own priority override always wins.
Runs after every sync, so deadline pressure rises as dates approach.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta

from .config import Config
from .db import now_iso

ACTIONABLE = ("my_action", "request", "waiting_on", "risk", "dependency")
OPEN = ("todo", "in_progress", "waiting")
IMPACT = {"high": 3, "medium": 2, "low": 1}


def _weekdays_after(a: date, b: date) -> int:
    """Weekdays d with a < d <= b (b > a). Constant time."""
    weeks, extra = divmod((b - a).days, 7)
    return weeks * 5 + sum(1 for i in range(1, extra + 1) if (a + timedelta(days=i)).weekday() < 5)


def _working_days(start: date, end: date) -> int:
    """Working days from start to end; zero or negative when end is today or past."""
    return _weekdays_after(start, end) if end > start else -_weekdays_after(end, start)


def deadline_points(due: str | None, today: date) -> int:
    if not due:
        return 0
    try:
        d = date.fromisoformat(due)
    except ValueError:
        return 0
    wd = _working_days(today, d)
    if wd <= 2:
        return 3  # overdue or within two working days
    if wd <= 5:
        return 2
    if wd <= 20:
        return 1
    return 0


def stakeholder_points(cfg: Config, customer: str | None, people: str) -> int:
    pts = cfg.customer_weight(customer)
    low = (people or "").lower()
    if any(k and k in low for k in cfg.key_people):
        pts += 1
    return min(pts, 3)


def score(cfg: Config, s: sqlite3.Row | dict, people: str, today: date) -> tuple[int, str, str]:
    impact = IMPACT.get(s["impact"] or "medium", 2)
    deadline = deadline_points(s["due_date"], today)
    stake = stakeholder_points(cfg, s["customer"], people)
    blocked = 1 if (s["blocked_by"] or "").strip() and not s["owner_is_me"] else 0
    total = impact + deadline + stake - blocked
    detail = f"impact {impact} + deadline {deadline} + stakeholder {stake}" + (
        f" - blocked {blocked}" if blocked else ""
    )
    prio = "P1" if total >= 7 else "P2" if total >= 5 else "P3"
    return total, detail, prio


def horizon(prio: str, s, today: date, age_days: float) -> str:
    due = s["due_date"]
    wd = _working_days(today, date.fromisoformat(due)) if due else None
    if prio == "P1" or (wd is not None and wd <= 2) or (s["type"] == "request" and age_days >= 2):
        return "now"
    if prio == "P2" or (wd is not None and wd <= 10):
        return "next"
    return "later"


def rescore(conn: sqlite3.Connection, cfg: Config, today: date | None = None) -> int:
    today = today or date.today()
    now = datetime.now(UTC)
    rows = conn.execute(
        """SELECT s.*, m.from_name, m.from_address, m.to_addresses, m.received_at
            FROM signals s LEFT JOIN messages m ON m.id = s.message_id
            WHERE s.status IN ('todo','in_progress','waiting','logged')
               OR (s.status = 'archived' AND s.due_date >= ?)""",
        (today.isoformat(),),
    ).fetchall()
    for s in rows:
        people = " ".join(
            [
                s["from_name"] or "",
                s["from_address"] or "",
                s["to_addresses"] or "",
                s["owner"] or "",
                s["counterparty"] or "",
            ]
        )
        total, detail, prio = score(cfg, s, people, today)
        if s["priority_override"]:
            prio = s["priority_override"]
        received = s["received_at"] or now.isoformat()
        try:
            age = (now - datetime.fromisoformat(received.replace("Z", "+00:00"))).total_seconds() / 86400
        except ValueError:
            age = 0
        status = s["status"]
        if (
            status == "archived"
            and prio == "P1"
            and s["status_source"] == "auto"
            and s["due_date"]
            and s["due_date"] >= today.isoformat()
        ):
            status = "waiting" if s["type"] == "waiting_on" else "todo"  # old mail, but a live deadline
        conn.execute(
            "UPDATE signals SET score=?, score_detail=?, priority=?, horizon=?, status=? WHERE id=?",
            (total, detail, prio, horizon(prio, s, today, age), status, s["id"]),
        )
    conn.commit()
    return len(rows)


def _later_from_others(conn, conversation_id: str, after: str) -> bool:
    return (
        conn.execute(
            """SELECT 1 FROM messages WHERE conversation_id = ? AND is_from_me = 0 AND deleted = 0
           AND COALESCE(sent_at, received_at) > ? LIMIT 1""",
            (conversation_id, after),
        ).fetchone()
        is not None
    )


def follow_up(conn: sqlite3.Connection, cfg: Config) -> dict:
    """Close requests you have answered; flag things you are waiting on that have gone quiet."""
    closed = escalated = 0
    rows = conn.execute(
        f"""SELECT s.id, s.type, s.status_source, s.created_at, s.due_date, m.conversation_id,
                   m.received_at, m.from_address
            FROM signals s JOIN messages m ON m.id = s.message_id
            WHERE s.status IN {OPEN} AND s.type IN ('request','waiting_on')"""
    ).fetchall()
    for r in rows:
        if r["type"] == "request" and r["status_source"] == "auto" and r["conversation_id"]:
            # A reply, not a forward: you wrote to the person who asked, after they asked.
            for reply in conn.execute(
                """SELECT sent_at, subject, to_addresses, cc_addresses FROM messages
                   WHERE conversation_id = ? AND is_from_me = 1 AND deleted = 0
                     AND COALESCE(sent_at, received_at) > ? ORDER BY sent_at""",
                (r["conversation_id"], r["received_at"]),
            ):
                recipients = {
                    a.lower()
                    for a in json.loads(reply["to_addresses"] or "[]") + json.loads(reply["cc_addresses"] or "[]")
                }
                subj = (reply["subject"] or "").lower()
                if (r["from_address"] or "").lower() in recipients and not subj.startswith(("fw", "fwd")):
                    conn.execute(
                        "UPDATE signals SET status='done', done_reason=?, done_at=?, updated_at=? WHERE id=?",
                        (f"Auto-closed: you replied on {(reply['sent_at'] or '')[:10]}", now_iso(), now_iso(), r["id"]),
                    )
                    closed += 1
                    break
        elif r["type"] == "waiting_on":
            since = r["received_at"] or r["created_at"]
            try:
                age = (datetime.now(UTC) - datetime.fromisoformat(since.replace("Z", "+00:00"))).days
            except ValueError:
                age = 0
            overdue = bool(r["due_date"]) and r["due_date"] < date.today().isoformat()
            quiet = r["conversation_id"] is None or not _later_from_others(conn, r["conversation_id"], since)
            flag = int((overdue or age >= cfg.escalate_after_days) and quiet)
            conn.execute("UPDATE signals SET escalate=? WHERE id=?", (flag, r["id"]))
            escalated += flag
    conn.commit()
    return {"closed": closed, "escalate": escalated}
