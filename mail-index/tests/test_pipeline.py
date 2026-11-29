from mailindex import autoclose, extract, sync
from mailindex.classify import is_noise, resolve_customer
from mailindex.graph import GraphError

from conftest import FakeClaude, FakeGraph, item, msg

INBOX = {"id": "f-inbox", "displayName": "Inbox", "path": "Inbox"}
CA = {"id": "f-ca", "displayName": "CA", "path": "Inbox/CA"}
JUNK = {"id": "f-junk", "displayName": "Junk Email", "path": "Junk Email"}


def delta_url(f):
    return f"/me/mailFolders/{f['id']}/messages/delta"


# ---------- customer rules ----------

def test_folder_beats_domain(cfg):
    assert resolve_customer(cfg, CA, "bob@clientb.example", []) == ("Client A", "folder")


def test_domain_match(cfg):
    assert resolve_customer(cfg, INBOX, "bob@clientb.example", ["alex@consultco.example"]) == ("Client B", "domain")


def test_internal_when_only_me_and_own_domain(cfg):
    assert resolve_customer(cfg, INBOX, "alex@consultco.example", ["accounts@consultco.example"]) == ("ConsultCo internal", "internal")


def test_unknown_external(cfg):
    assert resolve_customer(cfg, INBOX, "someone@prospect.example", ["alex@consultco.example"]) == (None, "none")


def test_noise_rules(cfg):
    assert is_noise(cfg, "newsletter@vendor.example")
    assert not is_noise(cfg, "noreply@planner.office365.com")  # keep list wins
    assert not is_noise(cfg, "bob@clientb.example")


# ---------- sync ----------

def _initial_pages():
    return {
        delta_url(INBOX): {"value": [msg("m1")], "@odata.nextLink": "next-inbox"},
        "next-inbox": {"value": [msg("m2", sender="newsletter@vendor.example", subject="Offer")],
                       "@odata.deltaLink": "delta-inbox-1"},
        delta_url(CA): {"value": [msg("m3", sender="carol@clienta.example", subject="Plan", conv="conv-3")],
                        "@odata.deltaLink": "delta-ca-1"},
    }


def test_initial_sync_pages_and_classifies(cfg, conn):
    g = FakeGraph([INBOX, CA, JUNK], _initial_pages())
    totals = sync.sync_all(conn, cfg, g, log=lambda *_: None)
    assert totals == {"folders": 2, "upserted": 3, "removed": 0}  # Junk skipped
    rows = {r["id"]: r for r in conn.execute("SELECT * FROM messages")}
    assert rows["m1"]["customer"] == "Client B" and rows["m1"]["extraction_status"] == "pending"
    assert rows["m2"]["extraction_status"] == "noise"
    assert rows["m3"]["customer"] == "Client A" and rows["m3"]["customer_source"] == "folder"
    links = {r["id"]: r["delta_link"] for r in conn.execute("SELECT * FROM folders")}
    assert links == {"f-inbox": "delta-inbox-1", "f-ca": "delta-ca-1"}


def test_incremental_sync_handles_removal_and_move(cfg, conn):
    sync.sync_all(conn, cfg, FakeGraph([INBOX, CA], _initial_pages()), log=lambda *_: None)
    # m1 moved Inbox -> CA: Graph reports it removed from Inbox and added to CA (same immutable id).
    pages = {
        "delta-ca-1": {"value": [msg("m1")], "@odata.deltaLink": "delta-ca-2"},
        "delta-inbox-1": {"value": [{"id": "m1", "@removed": {"reason": "deleted"}},
                                    {"id": "m2", "@removed": {"reason": "deleted"}}],
                          "@odata.deltaLink": "delta-inbox-2"},
    }
    sync.sync_all(conn, cfg, FakeGraph([CA, INBOX], pages), log=lambda *_: None)
    m1 = conn.execute("SELECT * FROM messages WHERE id='m1'").fetchone()
    m2 = conn.execute("SELECT * FROM messages WHERE id='m2'").fetchone()
    assert m1["deleted"] == 0 and m1["folder_id"] == "f-ca" and m1["customer"] == "Client A"
    assert m2["deleted"] == 1


def test_expired_delta_link_triggers_full_resync(cfg, conn):
    sync.sync_all(conn, cfg, FakeGraph([CA], _initial_pages()), log=lambda *_: None)
    pages = {"delta-ca-1": GraphError(410, "syncStateNotFound"),
             delta_url(CA): {"value": [], "@odata.deltaLink": "delta-ca-fresh"}}
    sync.sync_all(conn, cfg, FakeGraph([CA], pages), log=lambda *_: None)
    assert conn.execute("SELECT delta_link FROM folders WHERE id='f-ca'").fetchone()[0] == "delta-ca-fresh"


def test_body_truncation_flagged(cfg, conn):
    cfg.max_body_chars = 50
    pages = {delta_url(INBOX): {"value": [msg("m9", body="x" * 500)], "@odata.deltaLink": "d"}}
    sync.sync_all(conn, cfg, FakeGraph([INBOX], pages), log=lambda *_: None)
    r = conn.execute("SELECT body_text, body_truncated FROM messages WHERE id='m9'").fetchone()
    assert len(r["body_text"]) == 50 and r["body_truncated"] == 1


# ---------- extraction ----------

def _synced(cfg, conn):
    sync.sync_all(conn, cfg, FakeGraph([INBOX, CA], _initial_pages()), log=lambda *_: None)


def test_extraction_creates_tasks_with_initial_status(cfg, conn):
    _synced(cfg, conn)
    fake = FakeClaude({
        "Hello": {"category": "Delivery", "organisation": "Client B", "summary": "Report requested.",
                  "items": [item(), item(type="needs_reply", title="Confirm the date", priority="P2",
                                     suggested_message="Morning, Friday works. Alex"),
                            item(type="assigned_to_others", title="Book the room", owner="Bob",
                                 owner_is_me=False), item(type="decision", title="Agree scope")]},
    })
    stats = extract.run_extraction(conn, cfg, client=fake, log=lambda *_: None)
    assert stats["processed"] == 2 and stats["items"] == 4  # m2 is noise, never sent
    statuses = dict(conn.execute("SELECT type, status FROM tasks").fetchall())
    assert statuses == {"my_action": "todo", "needs_reply": "todo",
                        "assigned_to_others": "waiting", "decision": "logged"}
    req = fake.requests[0]
    assert req["fallbacks"] == "default" and req["output_config"]["effort"] == "medium"
    assert req["output_config"]["format"]["type"] == "json_schema"


def test_model_suggests_customer_only_when_rules_found_none(cfg, conn):
    pages = {delta_url(INBOX): {"value": [msg("m5", sender="pat@prospect.example", subject="Intro")],
                                "@odata.deltaLink": "d"}}
    sync.sync_all(conn, cfg, FakeGraph([INBOX], pages), log=lambda *_: None)
    fake = FakeClaude({"Intro": {"category": "Sales and business development", "organisation": "Prospect Ltd",
                                 "summary": "Intro.", "items": [item(title="Reply to intro")]}})
    extract.run_extraction(conn, cfg, client=fake, log=lambda *_: None)
    r = conn.execute("SELECT customer, customer_source FROM messages WHERE id='m5'").fetchone()
    assert tuple(r) == ("Prospect Ltd", "model")
    assert conn.execute("SELECT customer FROM tasks").fetchone()[0] == "Prospect Ltd"


def test_refusal_and_invalid_output_are_recorded_not_lost(cfg, conn):
    _synced(cfg, conn)
    extract.run_extraction(conn, cfg, client=FakeClaude({}, stop_reason="refusal"), log=lambda *_: None)
    assert {r[0] for r in conn.execute("SELECT extraction_status FROM messages WHERE is_noise=0")} == {"refused"}
    conn.execute("UPDATE messages SET extraction_status='pending' WHERE is_noise=0")
    extract.run_extraction(conn, cfg, client=FakeClaude({"Hello": "not json", "Plan": "{}"}), log=lambda *_: None)
    assert {r[0] for r in conn.execute("SELECT extraction_status FROM messages WHERE is_noise=0")} == {"error"}


def test_extraction_is_idempotent(cfg, conn):
    _synced(cfg, conn)
    fake = FakeClaude({"Hello": {"category": "Delivery", "organisation": "", "summary": "s", "items": [item()]}})
    extract.run_extraction(conn, cfg, client=fake, log=lambda *_: None)
    extract.run_extraction(conn, cfg, client=fake, log=lambda *_: None)
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
    assert len(fake.requests) == 2  # one per non-noise email, not repeated


def test_estimate_counts_only_pending(cfg, conn):
    _synced(cfg, conn)
    est = extract.estimate(cfg, extract.pending_rows(conn, 3650, None))
    assert est["emails"] == 2 and est["usd"] > 0


# ---------- auto-close ----------

def test_needs_reply_closes_when_i_reply(cfg, conn):
    _synced(cfg, conn)
    fake = FakeClaude({"Hello": {"category": "Delivery", "organisation": "", "summary": "s",
                                 "items": [item(type="needs_reply", title="Answer Bob")]}})
    extract.run_extraction(conn, cfg, client=fake, log=lambda *_: None)
    assert autoclose.close_replied(conn) == 0
    reply = msg("m6", sender="alex@consultco.example", to=("bob@clientb.example",),
                received="2026-11-21T09:00:00Z", subject="Re: Hello")
    sync.upsert_message(conn, cfg, INBOX, reply)
    assert autoclose.close_replied(conn) == 1
    t = conn.execute("SELECT status, done_reason FROM tasks").fetchone()
    assert t["status"] == "done" and "you replied on 2026-11-21" in t["done_reason"]


def test_autoclose_respects_manual_moves(cfg, conn):
    _synced(cfg, conn)
    fake = FakeClaude({"Hello": {"category": "Delivery", "organisation": "", "summary": "s",
                                 "items": [item(type="needs_reply")]}})
    extract.run_extraction(conn, cfg, client=fake, log=lambda *_: None)
    conn.execute("UPDATE tasks SET status='in_progress', status_source='user'")
    sync.upsert_message(conn, cfg, INBOX, msg("m7", sender="alex@consultco.example",
                                               received="2026-11-22T09:00:00Z"))
    assert autoclose.close_replied(conn) == 0
