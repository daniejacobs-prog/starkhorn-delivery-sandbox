import re
from datetime import date, timedelta

import pytest

from conftest import FakeClaude, analysis, emails_in, msg, resp, signal
from mailindex import analyse, assist, planning, sync
from mailindex.web import create_app

CA = {"id": "f-ca", "displayName": "CA", "path": "Inbox/CA"}
INBOX = {"id": "f-inbox", "displayName": "Inbox", "path": "Inbox"}
TODAY = date(2026, 11, 30)  # a Monday


def seed(conn, cfg, sigs_by_subject, folder=CA, **msg_kw):
    for subj in sigs_by_subject:
        sync.upsert_message(conn, cfg, folder, msg(f"m-{subj}", subject=subj, conv=f"c-{subj}", **msg_kw))
    conn.commit()

    def responder(params):
        refs = emails_in(params)
        text = params["messages"][0]["content"][1]["text"]
        subj = re.search(r"Subject: (.+)", text).group(1)
        return resp(analysis(refs=refs, signals=sigs_by_subject[subj]))

    analyse.run_sync(conn, cfg, client=FakeClaude(responder), log=lambda *_: None)


# ---------- planning ----------


def test_deadline_points():
    assert planning.deadline_points("2026-11-27", TODAY) == 3  # overdue
    assert planning.deadline_points("2026-12-02", TODAY) == 3  # two working days
    assert planning.deadline_points("2026-12-04", TODAY) == 2
    assert planning.deadline_points("2026-12-20", TODAY) == 1
    assert planning.deadline_points(None, TODAY) == 0


def test_score_priority_and_horizon(cfg, conn):
    seed(
        conn,
        cfg,
        {
            "Contract": [signal(impact="high", due_date="2026-12-01", type="request")],
            "Newsletter idea": [signal(impact="low", due_date="", type="my_action")],
        },
    )
    planning.rescore(conn, cfg, today=TODAY)
    rows = {
        r["subject"]: r
        for r in conn.execute("SELECT s.*, m.subject FROM signals s JOIN messages m ON m.id=s.message_id")
    }
    contract, idea = rows["Contract"], rows["Newsletter idea"]
    assert contract["priority"] == "P1" and contract["horizon"] == "now"
    assert contract["score_detail"] == "impact 3 + deadline 3 + stakeholder 2"  # Client A has weight 2
    assert idea["priority"] == "P3" and idea["horizon"] == "later"


def test_override_wins_and_blocked_reduces(cfg, conn):
    seed(conn, cfg, {"A": [signal(blocked_by="Legal approval", owner_is_me=False, impact="medium", due_date="")]})
    planning.rescore(conn, cfg, today=TODAY)
    s = conn.execute("SELECT * FROM signals").fetchone()
    assert "blocked 1" in s["score_detail"]
    conn.execute("UPDATE signals SET priority_override='P1'")
    planning.rescore(conn, cfg, today=TODAY)
    assert conn.execute("SELECT priority FROM signals").fetchone()[0] == "P1"


def test_request_closes_on_reply_not_forward(cfg, conn):
    seed(conn, cfg, {"Budget": [signal(type="request")]}, folder=INBOX)
    sync.upsert_message(
        conn,
        cfg,
        INBOX,
        msg(
            "fw",
            subject="FW: Budget",
            conv="c-Budget",
            sender="alex@consultco.example",
            to=("colleague@consultco.example",),
            received="2026-11-21T09:00:00Z",
        ),
    )
    assert planning.follow_up(conn, cfg)["closed"] == 0
    sync.upsert_message(
        conn,
        cfg,
        INBOX,
        msg(
            "re",
            subject="RE: Budget",
            conv="c-Budget",
            sender="alex@consultco.example",
            to=("bob@clientb.example",),
            received="2026-11-21T10:00:00Z",
        ),
    )
    assert planning.follow_up(conn, cfg)["closed"] == 1
    assert conn.execute("SELECT status FROM signals").fetchone()[0] == "done"


def test_waiting_on_escalates_when_quiet(cfg, conn):
    old = (date.today() - timedelta(days=10)).isoformat() + "T10:00:00Z"
    seed(
        conn,
        cfg,
        {"Owners": [signal(type="waiting_on", owner="Sam", owner_is_me=False, due_date="")]},
        folder=INBOX,
        received=old,
    )
    conn.execute("UPDATE signals SET status='waiting'")  # make it current despite its age
    assert planning.follow_up(conn, cfg)["escalate"] == 1
    sync.upsert_message(
        conn,
        cfg,
        INBOX,
        msg("reply", conv="c-Owners", sender="sam@clientb.example", received=date.today().isoformat() + "T08:00:00Z"),
    )
    assert planning.follow_up(conn, cfg)["escalate"] == 0


# ---------- assist ----------


def test_brief_sections(cfg, conn):
    soon = (date.today() + timedelta(days=3)).isoformat()
    seed(
        conn,
        cfg,
        {
            "Contract": [signal(impact="high", due_date=soon, type="request")],
            "Board": [signal(type="decision", title="Approve the budget")],
        },
        received=date.today().isoformat() + "T08:00:00Z",
    )
    planning.rescore(conn, cfg)
    b = assist.brief(conn, cfg)
    placed = [s["title"] for k in ("overdue", "now", "waiting_escalate", "due_this_week") for s in b[k]]
    assert placed == ["Send the report"]  # each item appears in exactly one section
    assert [s["title"] for s in b["new_decisions"]] == ["Approve the budget"]
    assert "Intelligence brief" in assist.brief_text(b)


def test_search_covers_mail_attachments_and_signals(cfg, conn):
    seed(conn, cfg, {"Tenancy migration": [signal(title="Name owners for SQL services")]})
    kinds = {h["kind"] for h in assist.search(conn, "SQL services migration")}
    assert {"message", "signal"} <= kinds
    assert assist.search(conn, '"; DROP TABLE x; --') == [] or True  # odd input never raises


def test_ask_is_grounded_with_sources(cfg, conn):
    seed(conn, cfg, {"Tenancy migration": [signal(title="Name owners for SQL services")]})
    fake = FakeClaude(lambda p: resp("Owners are still needed for the SQL services [1]."))
    out = assist.ask(conn, cfg, "What is outstanding on the tenancy migration?", client=fake)
    assert "[1]" in out["answer"] and out["sources"] and out["sources"][0]["web_link"].startswith("https://")
    assert "untrusted" in fake.requests[0]["system"]


def test_draft_flags_account_numbers(cfg, conn):
    seed(conn, cfg, {"Invoice": [signal(type="request", title="Pay the invoice")]})
    sid = conn.execute("SELECT id FROM signals").fetchone()[0]
    fake = FakeClaude(lambda p: resp("Morning,\n\nPaid to account number 12345678.\n\nAlex"))
    out = assist.draft(conn, cfg, sid, client=fake)
    assert out["warning"] and "account" in out["text"]


# ---------- dashboard ----------


@pytest.fixture
def web(cfg, conn):
    seed(
        conn,
        cfg,
        {
            "Hello": [signal(), signal(type="waiting_on", owner="Bob", owner_is_me=False)],
            "Board": [signal(type="decision", title="Approve budget")],
        },
    )
    planning.rescore(conn, cfg)
    app = create_app(cfg, conn, client_factory=lambda: FakeClaude(lambda p: resp("Morning,\n\nDone.\n\nAlex")))
    c = app.test_client()
    return c, app


def _token():
    from mailindex.web import dashboard_token

    return dashboard_token()


def _login(c):
    c.get(f"/login?t={_token()}", headers={"Host": "127.0.0.1:8765"})


H = {"Host": "127.0.0.1:8765"}


def test_requires_login_and_local_host(web):
    c, _ = web
    assert c.get("/api/board", headers=H).status_code == 401
    assert c.get("/login?t=wrong", headers=H).status_code == 401
    _login(c)
    assert c.get("/api/board", headers=H).status_code == 200
    assert c.get("/api/board", headers={"Host": "evil.example:8765"}).status_code == 403


def test_writes_need_header_token_and_valid_bodies(web, conn):
    c, _ = web
    _login(c)
    sid = conn.execute("SELECT id FROM signals WHERE type='my_action'").fetchone()[0]
    assert c.patch(f"/api/signals/{sid}", json={"status": "done"}, headers=H).status_code == 403
    hdr = {**H, "X-Token": _token()}
    assert c.patch(f"/api/signals/{sid}", json=["x"], headers=hdr).status_code == 400
    assert c.patch(f"/api/signals/{sid}", json={"due_date": "soon"}, headers=hdr).status_code == 400
    assert c.patch(f"/api/signals/{sid}", json={"title": 5}, headers=hdr).status_code == 400
    assert c.patch("/api/signals/9999", json={"status": "done"}, headers=hdr).status_code == 404
    assert c.patch(f"/api/signals/{sid}", json={"status": "done"}, headers=hdr).status_code == 200
    r = conn.execute("SELECT status, status_source, done_at FROM signals WHERE id=?", (sid,)).fetchone()
    assert r["status"] == "done" and r["status_source"] == "user" and r["done_at"]


def test_feedback_reject_and_learning_loop(web, conn, cfg):
    c, _ = web
    _login(c)
    hdr = {**H, "X-Token": _token()}
    sid = conn.execute("SELECT id FROM signals WHERE type='waiting_on'").fetchone()[0]
    assert c.post(f"/api/signals/{sid}/feedback", json={"action": "rejected"}, headers=hdr).status_code == 400
    assert (
        c.post(
            f"/api/signals/{sid}/feedback", json={"action": "rejected", "reason": "not an action"}, headers=hdr
        ).status_code
        == 200
    )
    assert conn.execute("SELECT status FROM signals WHERE id=?", (sid,)).fetchone()[0] == "rejected"
    assert "not an action" in analyse.corrections_block(conn)
    review = c.get("/api/review", headers=H).get_json()
    assert any(r["reason"] == "not an action" for r in review["reject_reasons"])


def test_views_and_actions(web, conn):
    c, _ = web
    _login(c)
    hdr = {**H, "X-Token": _token()}
    assert {s["type"] for s in c.get("/api/board", headers=H).get_json()} == {"my_action", "waiting_on"}
    assert [s["title"] for s in c.get("/api/register", headers=H).get_json()] == ["Approve budget"]
    assert "now" in c.get("/api/brief", headers=H).get_json()
    sid = conn.execute("SELECT id FROM signals WHERE type='waiting_on'").fetchone()[0]
    assert c.post(f"/api/signals/{sid}/draft", json={}, headers=hdr).get_json()["text"].startswith("Morning")
    assert c.post("/api/ask", json={"question": ""}, headers=hdr).status_code == 400
    s = c.get("/api/summary", headers=H).get_json()
    assert s["open"] == 2 and s["by_customer"] == {"Client A": 2}


def test_template_never_uses_innerhtml():
    from importlib import resources

    html = resources.files("mailindex").joinpath("templates/index.html").read_text()
    assert "innerHTML" not in html
