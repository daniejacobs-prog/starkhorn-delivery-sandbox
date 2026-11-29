"""Shared fixtures. All data here is fictional."""

from __future__ import annotations

import base64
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
        tenant_id="t",
        client_id="c",
        exclude_folders=["Junk Email", "Drafts"],
        priority_folders=["CA", "CA Sent"],
        my_name="Alex Example",
        my_addresses=["alex@consultco.example", "alex.example@clienta.example"],
        internal_name="ConsultCo internal",
        internal_domains=["consultco.example"],
        key_people=["carol@clienta.example"],
        max_chars_per_email=4000,
        max_chars_per_unit=20000,
        max_chars_per_attachment=3000,
        concurrency=2,
        daily_cap_usd=50.0,
        customers=[
            Customer(name="Client A", folders=["CA", "CA Sent"], domains=["clienta.example"], weight=2),
            Customer(name="Client B", folders=[], domains=["clientb.example"], weight=1),
        ],
    )


@pytest.fixture
def conn():
    from mailindex.db import connect

    return connect()


def msg(
    id_,
    subject="Hello",
    sender="bob@clientb.example",
    to=("alex@consultco.example",),
    received="2026-11-20T10:00:00Z",
    sent=None,
    body="Please send the report by Friday.",
    unique=None,
    conv="conv-1",
    imid=None,
    attachments=False,
):
    m = {
        "id": id_,
        "subject": subject,
        "from": {"emailAddress": {"address": sender, "name": sender.split("@")[0].title()}},
        "toRecipients": [{"emailAddress": {"address": a, "name": a}} for a in to],
        "ccRecipients": [],
        "receivedDateTime": received,
        "sentDateTime": sent or received,
        "body": {"contentType": "text", "content": body},
        "conversationId": conv,
        "internetMessageId": imid or f"<{id_}@x>",
        "webLink": f"https://outlook.office365.com/owa/?ItemID={id_}",
        "hasAttachments": attachments,
        "importance": "normal",
    }
    if unique is not None:
        m["uniqueBody"] = {"contentType": "text", "content": unique}
    return m


class FakeGraph:
    """Serves folder listings, scripted pages keyed by URL, attachments and calendar."""

    def __init__(self, folders, pages=None, attachments=None, raw=None, events=None):
        self.folders = folders
        self.pages = pages or {}
        self.attachments = attachments or {}  # message id -> list of attachment dicts
        self.raw = raw or {}
        self.events = events or []
        self.calls = []

    def list_folders(self):
        return self.folders

    def get(self, url, params=None):
        self.calls.append(url)
        if "/attachments/" in url and params and "$expand" in params:
            return self.raw[url]
        page = self.pages[url]
        if isinstance(page, list):  # a sequence of responses for repeated calls
            page = page.pop(0)
        if isinstance(page, Exception):
            raise page
        return page

    def get_bytes(self, url):
        return self.raw[url]

    def paged(self, url, params=None):
        mid = url.split("/messages/")[1].split("/")[0]
        yield from self.attachments.get(mid, [])

    def calendar_view(self, start, end):
        return self.events


def file_att(id_, name, data: bytes, inline=False, ctype="application/octet-stream"):
    return {
        "@odata.type": "#microsoft.graph.fileAttachment",
        "id": id_,
        "name": name,
        "contentType": ctype,
        "size": len(data),
        "isInline": inline,
        "contentBytes": base64.b64encode(data).decode(),
    }


def resp(payload, stop_reason="end_turn", usage=None):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return SimpleNamespace(
        stop_reason=stop_reason,
        stop_details=None,
        model="claude-opus-5-5",
        content=[SimpleNamespace(type="text", text=text)],
        usage=usage
        or SimpleNamespace(
            input_tokens=1000, output_tokens=300, cache_read_input_tokens=0, cache_creation_input_tokens=0
        ),
    )


class FakeClaude:
    """Mimics client.beta.messages.create and client.messages.batches."""

    def __init__(self, responder):
        self.responder = responder  # function(params) -> response or exception
        self.requests = []
        self.batches_created = []
        self._results = {}
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))
        self.messages = SimpleNamespace(
            batches=SimpleNamespace(
                create=self._batch_create, retrieve=self._batch_retrieve, results=self._batch_results
            )
        )

    def _create(self, **params):
        self.requests.append(params)
        out = self.responder(params)
        if isinstance(out, Exception):
            raise out
        return out

    def _batch_create(self, requests):
        bid = f"batch_{len(self.batches_created) + 1}"
        self.batches_created.append((bid, requests))
        results = []
        for r in requests:
            out = self.responder(dict(r["params"]))
            if isinstance(out, SimpleNamespace) and getattr(out, "content", None) is not None:
                results.append(
                    SimpleNamespace(custom_id=r["custom_id"], result=SimpleNamespace(type="succeeded", message=out))
                )
            else:
                results.append(SimpleNamespace(custom_id=r["custom_id"], result=out))
        self._results[bid] = results
        return SimpleNamespace(id=bid)

    def _batch_retrieve(self, bid):
        return SimpleNamespace(id=bid, processing_status="ended")

    def _batch_results(self, bid):
        return iter(self._results[bid])


def emails_in(params) -> list[str]:
    """The email refs present in a request, e.g. ['E1', 'E2']."""
    text = " ".join(b.get("text", "") for b in params["messages"][0]["content"] if b["type"] == "text")
    import re

    return re.findall(r'<email ref="(E\d+)">', text)


def analysis(signals=None, emails=None, attachments=None, refs=("E1",)):
    return {
        "emails": emails
        or [
            {"ref": r, "category": "Delivery", "organisation": "", "project": "", "summary": f"Summary of {r}."}
            for r in refs
        ],
        "attachments": attachments or [],
        "signals": signals or [],
    }


def signal(**over):
    base = {
        "email_ref": "E1",
        "type": "my_action",
        "title": "Send the report",
        "project": "",
        "owner": "Alex Example",
        "owner_is_me": True,
        "counterparty": "Bob",
        "due_date": "2026-11-21",
        "due_basis": "stated",
        "impact": "medium",
        "blocked_by": "",
        "sentiment": "none",
        "confidence": "high",
        "evidence": "Please send the report by Friday.",
    }
    base.update(over)
    return base
