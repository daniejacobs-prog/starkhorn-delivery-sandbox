"""Local kanban dashboard. Binds to 127.0.0.1 only.

Two guards stop other websites in your browser from reading or changing the
board: the Host header must be this machine (blocks DNS rebinding) and every
write must carry a per-launch token that only the page itself knows.
"""

from __future__ import annotations

import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone

from flask import Flask, abort, jsonify, render_template, request

from .db import connect, now_iso

STATUSES = ["todo", "in_progress", "waiting", "done"]
EDITABLE = {"status", "priority", "owner", "due_date", "title"}


def create_app(conn: sqlite3.Connection | None = None, port: int = 8765) -> Flask:
    app = Flask(__name__)
    token = secrets.token_urlsafe(32)
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    db = conn or connect()

    @app.before_request
    def _guard():
        if request.host not in allowed_hosts and not app.testing:
            abort(403)
        if request.method not in ("GET", "HEAD") and request.headers.get("X-Token") != token:
            abort(403)

    @app.after_request
    def _headers(resp):
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/")
    def index():
        return render_template("index.html", token=token)

    @app.get("/api/tasks")
    def tasks():
        done_since = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
        rows = db.execute(
            """
            SELECT t.*, m.subject, m.from_name, m.from_address, m.received_at, m.web_link,
                   m.summary, m.customer_source, m.deleted AS source_deleted
            FROM tasks t LEFT JOIN messages m ON m.id = t.message_id
            WHERE t.status != 'logged' AND (t.status != 'done' OR t.updated_at >= ?)
            ORDER BY CASE t.priority WHEN 'P1' THEN 1 WHEN 'P2' THEN 2 ELSE 3 END,
                     COALESCE(t.due_date, '9999-12-31'), m.received_at DESC
            """,
            (done_since,),
        ).fetchall()
        return jsonify([dict(r) for r in rows])

    @app.get("/api/decisions")
    def decisions():
        rows = db.execute(
            """SELECT t.id, t.customer, t.title, t.owner, t.evidence, t.created_at,
                      m.subject, m.received_at, m.web_link
               FROM tasks t LEFT JOIN messages m ON m.id = t.message_id
               WHERE t.type = 'decision' ORDER BY m.received_at DESC LIMIT 500"""
        ).fetchall()
        return jsonify([dict(r) for r in rows])

    @app.get("/api/summary")
    def summary():
        today = date.today().isoformat()
        open_rows = db.execute(
            "SELECT customer, priority, due_date, status FROM tasks WHERE status IN ('todo','in_progress','waiting')"
        ).fetchall()
        mail = db.execute(
            """SELECT COUNT(*) AS total,
                      SUM(extraction_status='pending') AS pending,
                      SUM(extraction_status='done') AS done,
                      SUM(extraction_status IN ('error','refused')) AS failed,
                      MAX(received_at) AS newest
               FROM messages WHERE deleted = 0"""
        ).fetchone()
        last_run = db.execute("SELECT finished_at FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        by_customer: dict[str, int] = {}
        for r in open_rows:
            by_customer[r["customer"] or "Unassigned"] = by_customer.get(r["customer"] or "Unassigned", 0) + 1
        return jsonify({
            "open": len(open_rows),
            "p1": sum(r["priority"] == "P1" for r in open_rows),
            "overdue": sum(bool(r["due_date"]) and r["due_date"] < today for r in open_rows),
            "waiting": sum(r["status"] == "waiting" for r in open_rows),
            "by_customer": dict(sorted(by_customer.items(), key=lambda kv: -kv[1])),
            "mail": dict(mail),
            "last_run": last_run["finished_at"] if last_run else None,
        })

    @app.patch("/api/tasks/<int:task_id>")
    def update(task_id: int):
        body = request.get_json(silent=True) or {}
        fields = {k: v for k, v in body.items() if k in EDITABLE}
        if not fields:
            abort(400)
        if "status" in fields and fields["status"] not in STATUSES:
            abort(400)
        if "priority" in fields and fields["priority"] not in ("P1", "P2", "P3"):
            abort(400)
        sets = ", ".join(f"{k} = ?" for k in fields)
        args = list(fields.values())
        extra = ", status_source = 'user', done_reason = NULL" if "status" in fields else ""
        cur = db.execute(
            f"UPDATE tasks SET {sets}{extra}, updated_at = ? WHERE id = ?",
            [*args, now_iso(), task_id],
        )
        db.commit()
        if cur.rowcount == 0:
            abort(404)
        return jsonify({"ok": True})

    return app


def serve(port: int) -> None:
    app = create_app(port=port)
    print(f"Dashboard on http://127.0.0.1:{port}  (Ctrl+C to stop)")
    app.run(host="127.0.0.1", port=port, debug=False)
