import io

from conftest import FakeGraph, file_att, msg
from mailindex import attachments, sync
from mailindex.classify import is_noise, resolve_customer
from mailindex.graph import GraphError

INBOX = {"id": "f-inbox", "displayName": "Inbox", "path": "Inbox"}
CA = {"id": "f-ca", "displayName": "CA", "path": "Inbox/CA"}
JUNK = {"id": "f-junk", "displayName": "Junk Email", "path": "Junk Email"}
quiet = lambda *_: None  # noqa: E731


def delta(f):
    return f"/me/mailFolders/{f['id']}/messages/delta"


# ---------- rules ----------


def test_customer_rules(cfg):
    assert resolve_customer(cfg, CA, "bob@clientb.example", []) == ("Client A", "folder")
    assert resolve_customer(cfg, INBOX, "bob@clientb.example", []) == ("Client B", "domain")
    assert resolve_customer(cfg, INBOX, "alex@consultco.example", ["acc@consultco.example"]) == (
        "ConsultCo internal",
        "internal",
    )
    assert resolve_customer(cfg, INBOX, "pat@prospect.example", []) == (None, "none")


def test_noise_rule_off_by_default(cfg):
    assert not is_noise(cfg, "newsletter@vendor.example")  # every email is analysed unless configured
    cfg.noise_sender_patterns = ["newsletter"]
    assert is_noise(cfg, "newsletter@vendor.example")


def test_strip_quoted_variants():
    assert sync.strip_quoted("Yes, agreed.\n\nFrom: Bob <b@x>\nSent: Monday\nTo: me\n\nOld text") == "Yes, agreed."
    assert sync.strip_quoted("Fine by me.\nOn Mon, 3 Nov 2026 at 10:00, Bob wrote:\n> old") == "Fine by me."
    assert sync.strip_quoted("Noted\n-----Original Message-----\nold") == "Noted"
    assert sync.strip_quoted("No quote at all") == "No quote at all"


# ---------- mail sync ----------


def test_priority_folders_first_and_excluded_skipped(cfg, conn):
    pages = {delta(INBOX): {"value": [], "@odata.deltaLink": "di"}, delta(CA): {"value": [], "@odata.deltaLink": "dc"}}
    g = FakeGraph([INBOX, JUNK, CA], pages)
    sync.sync_mail(conn, cfg, g, log=quiet)
    assert g.calls == [delta(CA), delta(INBOX)]


def test_unique_body_used_and_full_body_kept(cfg, conn):
    pages = {
        delta(CA): {
            "value": [msg("m1", body="New bit.\nFrom: X\nSent: y\nold", unique="New bit.")],
            "@odata.deltaLink": "d",
        }
    }
    sync.sync_mail(conn, cfg, FakeGraph([CA], pages), log=quiet)
    r = conn.execute("SELECT * FROM messages").fetchone()
    assert r["unique_body"] == "New bit." and "old" in r["body_text"]
    assert r["is_priority"] == 1 and r["customer"] == "Client A"


def test_interrupted_first_sync_resumes_from_saved_page(cfg, conn):
    pages = {
        delta(CA): {"value": [msg("m1")], "@odata.nextLink": "p2"},
        "p2": [GraphError(502, "bad gateway"), {"value": [msg("m2")], "@odata.deltaLink": "d"}],
    }
    g = FakeGraph([CA, INBOX], {**pages, delta(INBOX): {"value": [], "@odata.deltaLink": "di"}})
    totals = sync.sync_mail(conn, cfg, g, log=quiet)
    assert totals["failed"] == 1 and totals["folders"] == 1  # Inbox still synced
    assert conn.execute("SELECT page_link FROM folders WHERE id='f-ca'").fetchone()[0] == "p2"
    sync.sync_mail(conn, cfg, g, log=quiet)  # resumes at p2, not from scratch
    assert g.calls.count(delta(CA)) == 1
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2
    f = conn.execute("SELECT delta_link, page_link FROM folders WHERE id='f-ca'").fetchone()
    assert tuple(f) == ("d", None)


def test_move_between_folders_keeps_message(cfg, conn):
    sync.sync_mail(
        conn,
        cfg,
        FakeGraph(
            [INBOX, CA],
            {
                delta(INBOX): {"value": [msg("m1")], "@odata.deltaLink": "di1"},
                delta(CA): {"value": [], "@odata.deltaLink": "dc1"},
            },
        ),
        log=quiet,
    )
    sync.sync_mail(
        conn,
        cfg,
        FakeGraph(
            [CA, INBOX],
            {
                "dc1": {"value": [msg("m1")], "@odata.deltaLink": "dc2"},
                "di1": {"value": [{"id": "m1", "@removed": {"reason": "deleted"}}], "@odata.deltaLink": "di2"},
            },
        ),
        log=quiet,
    )
    r = conn.execute("SELECT folder_id, deleted, customer FROM messages WHERE id='m1'").fetchone()
    assert tuple(r) == ("f-ca", 0, "Client A")


def test_expired_delta_resyncs_and_marks_missing_as_deleted(cfg, conn):
    sync.sync_mail(
        conn, cfg, FakeGraph([CA], {delta(CA): {"value": [msg("m1"), msg("m2")], "@odata.deltaLink": "d1"}}), log=quiet
    )
    g = FakeGraph(
        [CA], {"d1": GraphError(410, "syncStateNotFound"), delta(CA): {"value": [msg("m1")], "@odata.deltaLink": "d2"}}
    )
    sync.sync_mail(conn, cfg, g, log=quiet)
    gone = dict(conn.execute("SELECT id, deleted FROM messages").fetchall())
    assert gone == {"m1": 0, "m2": 1}


def test_vanished_folder_marks_its_mail_deleted(cfg, conn):
    sync.sync_mail(conn, cfg, FakeGraph([CA], {delta(CA): {"value": [msg("m1")], "@odata.deltaLink": "d"}}), log=quiet)
    sync.sync_mail(conn, cfg, FakeGraph([], {}), log=quiet)
    assert conn.execute("SELECT deleted FROM messages WHERE id='m1'").fetchone()[0] == 1


def test_upsert_refreshes_identity_fields(cfg, conn):
    sync.upsert_message(conn, cfg, INBOX, msg("m1", sender="new@consultco.example"))
    cfg.my_addresses.append("new@consultco.example")
    sync.upsert_message(conn, cfg, INBOX, msg("m1", sender="new@consultco.example"))
    assert conn.execute("SELECT is_from_me FROM messages").fetchone()[0] == 1


def test_calendar_sync(cfg, conn):
    ev = {
        "id": "e1",
        "subject": "Steering group",
        "start": {"dateTime": "2026-12-01T10:00:00.0000000"},
        "end": {"dateTime": "2026-12-01T11:00:00.0000000"},
        "location": {"displayName": "Teams"},
        "organizer": {"emailAddress": {"address": "carol@clienta.example"}},
        "attendees": [{"emailAddress": {"address": "alex@consultco.example"}}],
        "isCancelled": False,
    }
    assert sync.sync_calendar(conn, cfg, FakeGraph([], events=[ev])) == 1
    assert conn.execute("SELECT customer FROM events").fetchone()[0] == "Client A"


# ---------- attachments ----------


def _xlsx() -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Vulns"
    ws.append(["Host", "Severity", "CVE"])
    for i in range(300):
        ws.append([f"srv{i}", ["Critical", "High", "Low"][i % 3], f"CVE-2026-{i:04d}"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _docx() -> bytes:
    import docx

    d = docx.Document()
    d.add_paragraph("Statement of work: delivery by 15 January.")
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def test_spreadsheet_profile_not_rows(cfg):
    status, text, profile = attachments.extract("scan.xlsx", "", _xlsx(), isolate=False)
    assert status == "extracted" and "srv299" in text
    assert "300 data rows" in profile and "Severity: Critical (100), High (100), Low (100)" in profile
    assert "srv299" not in profile and len(profile) < len(text) / 3


def test_formats_and_skips(cfg):
    assert attachments.extract("sow.docx", "", _docx(), isolate=False)[1].startswith("Statement of work")
    assert attachments.extract("a.csv", "", b"a,b\n1,2\n", isolate=False)[0] == "extracted"
    assert attachments.extract("logo.png", "", b"x" * 100, isolate=False)[0] == "skipped_small_image"
    assert attachments.extract("photo.jpg", "", b"x" * 50_000, isolate=False)[0] == "native"
    assert attachments.extract("bin.exe", "", b"MZ", isolate=False)[0] == "unsupported"
    assert attachments.extract("broken.docx", "", b"not a zip", isolate=False)[0] == "error"


def test_scanned_pdf_goes_native(cfg):
    from pypdf import PdfWriter

    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    w.write(buf)
    assert attachments.extract("scan.pdf", "", buf.getvalue(), isolate=False)[0] == "native"


def test_isolated_parser_runs_in_child_process(cfg):
    status, text, _ = attachments.extract("sow.docx", "", _docx(), isolate=True)
    assert status == "extracted" and "Statement of work" in text


def test_ingest_dedupes_by_hash_and_handles_kinds(cfg, conn):
    data = _docx()
    for mid in ("m1", "m2"):
        sync.upsert_message(conn, cfg, CA, msg(mid, attachments=True))
    g = FakeGraph(
        [CA],
        attachments={
            "m1": [
                file_att("a1", "sow.docx", data),
                file_att("a2", "logo.png", b"x" * 20000, inline=True),
                file_att("a5", "screenshot.png", b"y" * 150000, inline=True),
                {"@odata.type": "#microsoft.graph.itemAttachment", "id": "a3", "name": "Fwd"},
                {
                    "@odata.type": "#microsoft.graph.referenceAttachment",
                    "id": "a4",
                    "name": "Plan",
                    "sourceUrl": "https://sharepoint.example/plan",
                },
            ],
            "m2": [file_att("b1", "copy-of-sow.docx", data)],
        },
        raw={
            "/me/messages/m1/attachments/a3": {
                "item": {
                    "subject": "Old",
                    "body": {"content": "Inner text"},
                    "from": {"emailAddress": {"address": "x@y"}},
                }
            }
        },
    )
    stats = attachments.ingest_pending(conn, cfg, g, log=quiet, isolate=False)
    assert stats == {"messages": 2, "attachments": 6, "errors": 0}
    st = dict(conn.execute("SELECT id, status FROM attachments").fetchall())
    assert st == {
        "a1": "extracted",
        "a2": "skipped_inline",
        "a5": "native",
        "a3": "extracted",
        "a4": "reference_link",
        "b1": "extracted",
    }
    shas = {r[0] for r in conn.execute("SELECT sha256 FROM attachments WHERE id IN ('a1','b1')")}
    assert len(shas) == 1
    hits = conn.execute("SELECT COUNT(*) FROM search WHERE search MATCH 'statement'").fetchone()[0]
    assert hits == 2


def test_attachment_failures_retry_then_give_up(cfg, conn):
    sync.upsert_message(conn, cfg, CA, msg("m1", attachments=True))
    conn.commit()  # sync commits each page before attachments are fetched

    class Broken(FakeGraph):
        def paged(self, url, params=None):
            raise GraphError(500, "boom")

    for _ in range(3):
        attachments.ingest_pending(conn, cfg, Broken([CA]), log=quiet, isolate=False)
    r = conn.execute("SELECT attachments_status, att_attempts FROM messages").fetchone()
    assert tuple(r) == ("failed", 3)


def test_own_client_address_beats_misfiled_folder(cfg):
    cfg.customers[1].domains.append("clientb.example")
    cfg.my_addresses.append("alex.x@clientb.example")
    # Sent from the Client B identity but copied into Client A's sent folder
    assert resolve_customer(cfg, CA, "alex.x@clientb.example", ["vendor@hcl.example"]) == ("Client B", "address")
    # Ordinary mail in the Client A folder still follows the folder
    assert resolve_customer(cfg, CA, "bob@other.example", []) == ("Client A", "folder")
