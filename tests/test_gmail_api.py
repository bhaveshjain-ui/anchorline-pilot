"""Gmail REST client: token refresh + caching, send with threadId/raw, read/parse, mark processed; send_email via API."""
import base64
import json
from email import message_from_bytes

import httpx
import pytest
from sqlalchemy import select

from app.config import Settings
from app.email_io.gmail_api import GmailClient, GmailNotConfigured, PROCESSED_LABEL
from app.email_io.smtp import send_email
from app.models import EmailRecord

TOKEN = '{"client_id":"cid","client_secret":"csecret","refresh_token":"rtok"}'
CFG = Settings(_env_file=None, GMAIL_TOKEN_JSON=TOKEN, GMAIL_ADDRESS="bot@gmail.com")


def b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


class FakeHTTP:
    def __init__(self):
        self.calls = []
        self.labels = []

    def post(self, url, data=None, **kw):
        self.calls.append(("POST", url, data))
        return httpx.Response(200, json={"access_token": "atok", "expires_in": 3600}, request=httpx.Request("POST", url))

    def request(self, method, url, headers=None, params=None, json=None):
        self.calls.append((method, url, json or params, headers))
        req = httpx.Request(method, url)
        assert headers["Authorization"] == "Bearer atok"
        if url.endswith("/messages/send"):
            return httpx.Response(200, json={"id": "s1"}, request=req)
        if url.endswith("/messages") and method == "GET":
            return httpx.Response(200, json={"messages": [{"id": "a"}, {"id": "b"}]}, request=req)
        if url.endswith("/messages/a"):
            return httpx.Response(200, request=req, json={"id": "a", "threadId": "t", "labelIds": ["UNREAD"], "payload": {
                "mimeType": "multipart/alternative",
                "headers": [{"name": "From", "value": "K <k@x.co>"}, {"name": "Subject", "value": "Hi"},
                            {"name": "Message-ID", "value": "<id1@x.co>"}],
                "parts": [{"mimeType": "text/html", "body": {"data": b64("<p>Hello <b>there</b></p>")}},
                          {"mimeType": "text/plain", "body": {"data": b64("Hello there")}}]}})
        if url.endswith("/labels") and method == "GET":
            return httpx.Response(200, json={"labels": self.labels}, request=req)
        if url.endswith("/labels") and method == "POST":
            self.labels.append({"id": "L1", "name": json["name"]})
            return httpx.Response(200, json={"id": "L1"}, request=req)
        if url.endswith("/modify"):
            return httpx.Response(200, json={}, request=req)
        raise AssertionError(url)


def test_not_configured():
    with pytest.raises(GmailNotConfigured):
        GmailClient(Settings(_env_file=None))
    with pytest.raises(GmailNotConfigured):
        GmailClient(Settings(_env_file=None, GMAIL_TOKEN_JSON="not json"))


def test_token_refreshed_once_and_cached():
    http = FakeHTTP()
    g = GmailClient(CFG, http=http, sleep=lambda x: None)
    g.list_unread()
    g.list_unread()
    token_calls = [c for c in http.calls if c[0] == "POST"]
    assert len(token_calls) == 1 and token_calls[0][2]["grant_type"] == "refresh_token"
    assert token_calls[0][2]["refresh_token"] == "rtok"


def test_read_parse_and_mark_processed():
    http = FakeHTTP()
    g = GmailClient(CFG, http=http, sleep=lambda x: None)
    assert g.list_unread() == ["a", "b"]
    m = g.get_message("a")
    assert m["from"] == "K <k@x.co>" and m["message_id"] == "<id1@x.co>" and m["body"] == "Hello there"
    assert m["thread_id"] == "t"
    g.mark_processed("a")
    g.mark_processed("a")
    mod = [c for c in http.calls if c[1].endswith("/modify")]
    assert mod[0][2] == {"addLabelIds": ["L1"], "removeLabelIds": ["UNREAD"]}
    assert http.labels == [{"id": "L1", "name": PROCESSED_LABEL}]          # label created once


def test_send_email_through_gmail_api_threaded_and_once(session):
    http = FakeHTTP()
    g = GmailClient(CFG, http=http, sleep=lambda x: None)
    st = send_email(session, to="squad_1@pg27.mesaschool.co", subject="Re: Q", text="Answer", html=None,
                    message_id="<r1@anchorline.pilot>", kind="reply", settings=CFG, in_reply_to="<q1@x.co>",
                    references="<q0@x.co>", thread_id="T9", gmail=g)
    assert st == "sent"
    sends = [c for c in http.calls if c[1].endswith("/messages/send")]
    body = sends[0][2]
    assert body["threadId"] == "T9"
    m = message_from_bytes(base64.urlsafe_b64decode(body["raw"]))
    assert m["In-Reply-To"] == "<q1@x.co>" and m["References"] == "<q0@x.co> <q1@x.co>"
    assert m["To"] == "squad_1@pg27.mesaschool.co" and m["Message-ID"] == "<r1@anchorline.pilot>"
    assert send_email(session, to="x@y.co", subject="Re: Q", text="Answer", html=None, message_id="<r1@anchorline.pilot>",
                      kind="reply", settings=CFG, gmail=g) == "already_sent"
    assert len([c for c in http.calls if c[1].endswith("/messages/send")]) == 1
    rec = session.scalar(select(EmailRecord))
    assert rec.action_taken == "sent" and "rtok" not in json.dumps(rec.body or "")


def test_daily_report_uses_gmail_api_when_token_set(session):
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    from app.reporting.send_daily import send_daily_report
    from scripts.init_db import seed
    seed(session)
    http = FakeHTTP()
    import app.email_io.gmail_api as gapi
    orig = gapi.GmailClient

    class Patched(orig):
        def __init__(self, settings, http_=None, sleep=None):
            super().__init__(settings, http=http, sleep=lambda x: None)
    gapi.GmailClient = Patched
    try:
        now = datetime(2026, 12, 16, 19, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
        s = Settings(_env_file=None, GMAIL_TOKEN_JSON=TOKEN, REPORT_TO="squad_1@pg27.mesaschool.co")
        assert send_daily_report(session, now=now, settings=s) == "sent"
    finally:
        gapi.GmailClient = orig
    sends = [c for c in http.calls if c[1].endswith("/messages/send")]
    m = message_from_bytes(base64.urlsafe_b64decode(sends[0][2]["raw"]))
    assert m["To"] == "squad_1@pg27.mesaschool.co" and "daily report" in m["Subject"].lower()
