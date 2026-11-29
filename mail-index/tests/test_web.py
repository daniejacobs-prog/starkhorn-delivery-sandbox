import re

import pytest

from mailindex import extract, sync
from mailindex.web import create_app

from conftest import FakeClaude, FakeGraph, item, msg

INBOX = {"id": "f-inbox", "displayName": "Inbox", "path": "Inbox"}


@pytest.fixture
def seeded(cfg, conn):
    pages = {f"/me/mailFolders/{INBOX['id']}/messages/delta":
             {"value": [msg("m1", subject="Hello"), msg("m2", subject="Board", conv="c2")],
              "@odata.deltaLink": "d"}}
    sync.sync_all(conn, cfg, FakeGraph([INBOX], pages), log=lambda *_: None)
    fake = FakeClaude({
        "Hello": {"category": "Delivery", "organisation": "Client B", "summary": "s",
                  "items": [item(due_date="2000-01-01"), item(type="assigned_to_others", priority="P3", due_date="")]},
        "Board": {"category": "Governance and reporting", "organisation": "Client B", "summary": "s",
                  "items": [item(type="decision", title="Approve budget")]},
    })
    extract.run_extraction(conn, cfg, client=fake, log=lambda *_: None)
    return conn


def _app(conn, testing=True):
    app = create_app(conn, port=8765)
    app.testing = testing
    return app


def _token(client):
    html = client.get("/").get_data(as_text=True)
    return re.search(r'const TOKEN = "([^"]+)"', html).group(1)


def test_board_and_summary(seeded):
    c = _app(seeded).test_client()
    tasks = c.get("/api/tasks").get_json()
    assert {t["type"] for t in tasks} == {"my_action", "assigned_to_others"}  # decisions not on board
    s = c.get("/api/summary").get_json()
    assert s["open"] == 2 and s["p1"] == 1 and s["overdue"] == 1 and s["waiting"] == 1
    assert s["by_customer"] == {"Client B": 2}
    decisions = c.get("/api/decisions").get_json()
    assert [d["title"] for d in decisions] == ["Approve budget"]


def test_patch_requires_token(seeded):
    c = _app(seeded).test_client()
    tid = c.get("/api/tasks").get_json()[0]["id"]
    assert c.patch(f"/api/tasks/{tid}", json={"status": "done"}).status_code == 403
    tok = _token(c)
    r = c.patch(f"/api/tasks/{tid}", json={"status": "done"}, headers={"X-Token": tok})
    assert r.status_code == 200
    row = seeded.execute("SELECT status, status_source FROM tasks WHERE id=?", (tid,)).fetchone()
    assert tuple(row) == ("done", "user")


def test_patch_validates_fields(seeded):
    c = _app(seeded).test_client()
    tok = _token(c)
    tid = c.get("/api/tasks").get_json()[0]["id"]
    assert c.patch(f"/api/tasks/{tid}", json={"status": "bogus"}, headers={"X-Token": tok}).status_code == 400
    assert c.patch(f"/api/tasks/{tid}", json={"message_id": "x"}, headers={"X-Token": tok}).status_code == 400
    assert c.patch("/api/tasks/99999", json={"priority": "P2"}, headers={"X-Token": tok}).status_code == 404


def test_foreign_host_rejected(seeded):
    c = _app(seeded, testing=False).test_client()
    assert c.get("/api/tasks", headers={"Host": "evil.example:8765"}).status_code == 403
    assert c.get("/api/tasks", headers={"Host": "127.0.0.1:8765"}).status_code == 200


def test_template_never_uses_innerhtml():
    from importlib import resources
    html = resources.files("mailindex").joinpath("templates/index.html").read_text()
    assert "innerHTML" not in html  # email content is untrusted; DOM is built with textContent
