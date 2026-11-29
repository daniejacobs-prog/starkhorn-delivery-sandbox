"""Local dashboard. Binds to 127.0.0.1 only.

Access control: a random token is stored in the data folder (owner-only).
'mailindex open' visits /login?t=<token>, which sets an HttpOnly, SameSite=Strict
cookie. Every other route needs that cookie, writes also need the token in a
header, and the Host header must be this machine (blocks DNS rebinding).
"""

from __future__ import annotations

import hmac
import secrets
import sqlite3
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

from flask import Flask, abort, g, jsonify, redirect, render_template, request

from . import assist
from .config import Config, data_dir
from .db import connect, now_iso

STATUSES = {"todo", "in_progress", "waiting", "done"}
REJECT_REASONS = {"not an action", "wrong owner", "duplicate", "wrong priority", "wrong customer", "other"}
OPEN = "('todo','in_progress','waiting')"


def dashboard_token() -> str:
    path = data_dir() / "dashboard.token"
    if not path.exists():
        path.write_text(secrets.token_urlsafe(32))
        path.chmod(0o600)
    return path.read_text().strip()


def create_app(cfg: Config, conn=None, port: int | None = None, client_factory=None) -> Flask:
    app = Flask(__name__)
    token = dashboard_token()
    port = port or cfg.port
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    client = client_factory or (lambda: None)

    class _DB:
        """One SQLite connection per request (the server is multi-threaded); tests may inject one."""

        def __getattr__(self, name):
            if conn is not None:
                return getattr(conn, name)
            if "db" not in g:
                g.db = connect()
            return getattr(g.db, name)

    db = cast(sqlite3.Connection, _DB())  # behaves as a connection; see _DB

    @app.teardown_appcontext
    def _close(_exc):
        c = g.pop("db", None)
        if c is not None:
            c.close()

    @app.before_request
    def _guard():
        if request.host not in allowed_hosts:
            abort(403)
        if request.path == "/login":
            return None
        if not hmac.compare_digest(request.cookies.get("mi", ""), token):
            abort(401)
        if request.method not in ("GET", "HEAD") and not hmac.compare_digest(request.headers.get("X-Token", ""), token):
            abort(403)

    @app.after_request
    def _headers(resp):
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; connect-src 'self'; "
            "img-src 'self' data:; frame-ancestors 'none'"
        )
        return resp

    @app.get("/login")
    def login():
        if not hmac.compare_digest(request.args.get("t", ""), token):
            abort(401)
        resp = redirect("/")
        resp.set_cookie("mi", token, httponly=True, samesite="Strict", max_age=60 * 60 * 24 * 365)
        return resp

    @app.get("/")
    def index():
        return render_template("index.html", token=token)

    rows = lambda sql, *a: [dict(r) for r in db.execute(sql, a)]  # noqa: E731
    SIGNAL_SELECT = """SELECT s.*, m.subject, m.from_name, m.from_address, m.received_at, m.web_link,
                              m.summary AS email_summary, m.customer_source, m.deleted AS source_deleted
                       FROM signals s LEFT JOIN messages m ON m.id = s.message_id"""

    @app.get("/api/board")
    def board():
        since = (datetime.now(UTC) - timedelta(days=14)).isoformat()
        return jsonify(
            rows(
                f"""{SIGNAL_SELECT}
            WHERE s.status IN {OPEN} OR (s.status = 'done' AND s.updated_at >= ?)
            ORDER BY CASE s.priority WHEN 'P1' THEN 1 WHEN 'P2' THEN 2 ELSE 3 END,
                     s.score DESC, COALESCE(s.due_date, '9999-12-31')""",
                since,
            )
        )

    @app.get("/api/register")
    def register():
        return jsonify(
            rows(f"""{SIGNAL_SELECT}
            WHERE s.type IN ('decision','relationship','opportunity') AND s.status != 'rejected'
            ORDER BY m.received_at DESC LIMIT 1000""")
        )

    @app.get("/api/brief")
    def brief():
        return jsonify(assist.brief(db, cfg))

    @app.get("/api/review")
    def review():
        return jsonify(assist.review_stats(db))

    @app.get("/api/search")
    def search():
        return jsonify(assist.search(db, request.args.get("q", ""), limit=50))

    @app.get("/api/summary")
    def summary():
        today = date.today().isoformat()
        open_rows = rows(
            f"SELECT customer, priority, due_date, status, horizon, escalate FROM signals WHERE status IN {OPEN}"
        )
        mail = db.execute(
            """SELECT COUNT(*) AS total, SUM(extraction_status IN ('pending','batched')) AS pending,
                      SUM(extraction_status = 'done') AS analysed,
                      SUM(extraction_status IN ('error','refused')) AS failed,
                      (SELECT COUNT(*) FROM attachments) AS attachments
               FROM messages WHERE deleted = 0 AND extraction_status != 'duplicate'"""
        ).fetchone()
        last = db.execute("SELECT finished_at FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        by_customer: dict[str, int] = {}
        for r in open_rows:
            by_customer[r["customer"] or "Unassigned"] = by_customer.get(r["customer"] or "Unassigned", 0) + 1
        return jsonify(
            {
                "open": len(open_rows),
                "p1": sum(r["priority"] == "P1" for r in open_rows),
                "overdue": sum(bool(r["due_date"]) and r["due_date"] < today for r in open_rows),
                "now": sum(r["horizon"] == "now" for r in open_rows),
                "escalate": sum(bool(r["escalate"]) for r in open_rows),
                "by_customer": dict(sorted(by_customer.items(), key=lambda kv: -kv[1])),
                "mail": dict(mail),
                "last_run": last["finished_at"] if last else None,
                "today": today,
            }
        )

    def _body() -> dict:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            abort(400)
        return body

    def _exists(sid: int):
        if not db.execute("SELECT 1 FROM signals WHERE id = ?", (sid,)).fetchone():
            abort(404)

    @app.patch("/api/signals/<int:sid>")
    def update(sid: int):
        body = _body()
        fields: dict[str, Any] = {}
        _exists(sid)
        if "status" in body:
            if body["status"] not in STATUSES:
                abort(400)
            fields.update(
                status=body["status"],
                status_source="user",
                done_at=now_iso() if body["status"] == "done" else None,
                done_reason=None,
            )
        if "priority" in body:
            if body["priority"] not in ("P1", "P2", "P3", None):
                abort(400)
            fields.update(priority_override=body["priority"], priority=body["priority"])
        for key, limit in (("title", 300), ("owner", 120)):
            if key in body:
                if not isinstance(body[key], str) or not body[key].strip():
                    abort(400)
                fields[key] = body[key].strip()[:limit]
        if "due_date" in body:
            v = body["due_date"]
            if v not in (None, ""):
                try:
                    date.fromisoformat(v)
                except (TypeError, ValueError):
                    abort(400)
            fields["due_date"] = v or None
        if not fields:
            abort(400)
        sets = ", ".join(f"{k} = ?" for k in fields)
        db.execute(f"UPDATE signals SET {sets}, updated_at = ? WHERE id = ?", [*fields.values(), now_iso(), sid])
        action = "done" if fields.get("status") == "done" else "edited"
        assist.record_feedback(db, sid, action, None)
        db.commit()
        return jsonify({"ok": True})

    @app.post("/api/signals/<int:sid>/feedback")
    def feedback(sid: int):
        body = _body()
        _exists(sid)
        action, reason = body.get("action"), body.get("reason")
        if action not in ("confirmed", "rejected"):
            abort(400)
        if action == "rejected":
            if reason not in REJECT_REASONS:
                abort(400)
            db.execute(
                "UPDATE signals SET status = 'rejected', status_source = 'user', updated_at = ? WHERE id = ?",
                (now_iso(), sid),
            )
        assist.record_feedback(db, sid, action, reason)
        db.commit()
        return jsonify({"ok": True})

    @app.post("/api/signals/<int:sid>/draft")
    def draft(sid: int):
        _exists(sid)
        return jsonify(assist.draft(db, cfg, sid, client=client()))

    @app.post("/api/ask")
    def ask():
        q = _body().get("question")
        if not isinstance(q, str) or not q.strip() or len(q) > 1000:
            abort(400)
        return jsonify(assist.ask(db, cfg, q.strip(), client=client()))

    return app


def serve(cfg: Config) -> None:
    import logging

    logging.getLogger("werkzeug").setLevel(logging.WARNING)  # access lines would record the sign-in link
    app = create_app(cfg)
    print(f"Dashboard on http://127.0.0.1:{cfg.port}  (open it with 'mailindex open')")
    app.run(host="127.0.0.1", port=cfg.port, debug=False, threaded=True)
