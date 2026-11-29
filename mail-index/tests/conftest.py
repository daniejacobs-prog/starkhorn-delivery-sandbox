"""Shared fixtures. All data here is fictional."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from mailindex.config import Config, Customer


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILINDEX_HOME", str(tmp_path))


@pytest.fixture
def cfg() -> Config:
    return Config(
        tenant_id="t", client_id="c",
        exclude_folders=["Junk Email", "Deleted Items"],
        backfill_days=0,
        my_name="Alex Example",
        my_addresses=["alex@consultco.example", "alex.example@clienta.example"],
        internal_name="ConsultCo internal", internal_domains=["consultco.example"],
        model="claude-opus-5-5", effort="medium", extract_since_days=3650,
        max_body_chars=2000, concurrency=2, price_input_per_mtok=4.0, price_output_per_mtok=20.0,
        port=8765,
        noise_sender_patterns=["noreply", "newsletter"],
        keep_sender_patterns=["planner.office365.com"],
        customers=[
            Customer(name="Client A", folders=["CA", "CA Sent"], domains=["clienta.example"]),
            Customer(name="Client B", folders=[], domains=["clientb.example"]),
        ],
    )


@pytest.fixture
def conn():
    from mailindex.db import connect
    return connect()


def msg(id_, subject="Hello", sender="bob@clientb.example", to=("alex@consultco.example",),
        received="2026-11-20T10:00:00Z", sent=None, body="Please send the report by Friday.",
        conv="conv-1"):
    return {
        "id": id_, "subject": subject,
        "from": {"emailAddress": {"address": sender, "name": sender.split("@")[0].title()}},
        "toRecipients": [{"emailAddress": {"address": a, "name": a}} for a in to],
        "ccRecipients": [],
        "receivedDateTime": received, "sentDateTime": sent or received,
        "body": {"contentType": "text", "content": body},
        "conversationId": conv, "internetMessageId": f"<{id_}@x>",
        "webLink": f"https://outlook.office365.com/owa/?ItemID={id_}",
        "hasAttachments": False, "importance": "normal",
    }


class FakeGraph:
    """Serves folder listings and scripted delta pages keyed by URL."""

    def __init__(self, folders, pages):
        self.folders = folders
        self.pages = pages  # url -> page dict, or Exception to raise
        self.calls = []

    def list_folders(self):
        return self.folders

    def get(self, url, params=None):
        self.calls.append((url, params))
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        return page


class FakeClaude:
    """Mimics client.beta.messages.create, returning scripted JSON per subject."""

    def __init__(self, by_subject, stop_reason="end_turn"):
        self.by_subject = by_subject
        self.stop_reason = stop_reason
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        content = kwargs["messages"][0]["content"]
        subject = next(l for l in content.splitlines() if l.startswith("Subject: "))[9:]
        payload = self.by_subject.get(subject, {"category": "Administration", "organisation": "",
                                                "summary": "Nothing to do.", "items": []})
        text = payload if isinstance(payload, str) else json.dumps(payload)
        return SimpleNamespace(stop_reason=self.stop_reason, stop_details=None,
                               content=[SimpleNamespace(type="text", text=text)])


def item(**over):
    base = {"type": "my_action", "title": "Send the report", "owner": "Alex Example",
            "owner_is_me": True, "due_date": "2026-11-21", "due_basis": "stated", "priority": "P1",
            "confidence": "high", "evidence": "Please send the report by Friday.",
            "suggested_message": ""}
    base.update(over)
    return base
