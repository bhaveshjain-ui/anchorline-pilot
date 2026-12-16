"""Gmail REST API client (OAuth refresh token, no password).

settings.GMAIL_TOKEN_JSON = {"client_id", "client_secret", "refresh_token", optional "token_uri"} (written once by
scripts/gmail_signin.py; a secret that lives only in .env / the host's environment). Scopes used: gmail.send and
gmail.modify (read + mark). Every call has a timeout and retries; tokens are never logged."""
from __future__ import annotations

import base64
import html as html_lib
import json
import logging
import re
import time
from typing import Any, Optional

import httpx

from app.retry import call_with_retries

log = logging.getLogger(__name__)
API = "https://gmail.googleapis.com/gmail/v1/users/me"
TOKEN_URI = "https://oauth2.googleapis.com/token"
PROCESSED_LABEL = "Anchorline/processed"
DEFAULT_QUERY = "in:inbox is:unread newer_than:7d"
MAX_BODY_CHARS = 8000
TIMEOUT_S = 20.0


class GmailNotConfigured(RuntimeError):
    pass


def _b64url_decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _strip_html(s: str) -> str:
    s = re.sub(r"(?is)<(script|style).*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html_lib.unescape(s)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", s)).strip()


def _walk_parts(part: dict, out: dict[str, list[str]]) -> None:
    mime = (part.get("mimeType") or "").lower()
    data = (part.get("body") or {}).get("data")
    if data and mime in ("text/plain", "text/html"):
        try:
            out[mime].append(_b64url_decode(data).decode("utf-8", errors="replace"))
        except (ValueError, TypeError):
            pass
    for p in part.get("parts") or []:
        _walk_parts(p, out)


class GmailClient:
    def __init__(self, settings: Any, http: Optional[Any] = None, sleep=None):
        raw = getattr(settings, "GMAIL_TOKEN_JSON", "") or ""
        if not raw.strip():
            raise GmailNotConfigured("GMAIL_TOKEN_JSON is not set")
        try:
            tok = json.loads(raw)
            self._client_id, self._client_secret = tok["client_id"], tok["client_secret"]
            self._refresh = tok["refresh_token"]
        except (ValueError, KeyError, TypeError) as e:
            raise GmailNotConfigured(f"GMAIL_TOKEN_JSON is not valid ({type(e).__name__})") from None
        self._token_uri = tok.get("token_uri") or TOKEN_URI
        self.http = http or httpx.Client(timeout=TIMEOUT_S)
        self._access: Optional[str] = None
        self._expires = 0.0
        self._label_id: Optional[str] = None
        self._retry_kw = {"sleep": sleep} if sleep else {}

    # ------------------------------------------------------------------ auth
    def _token(self) -> str:
        if self._access and time.time() < self._expires - 60:
            return self._access

        def go():
            r = self.http.post(self._token_uri, data={
                "client_id": self._client_id, "client_secret": self._client_secret,
                "refresh_token": self._refresh, "grant_type": "refresh_token"})
            r.raise_for_status()
            return r.json()
        j = call_with_retries(go, what="gmail token refresh", attempts=3, **self._retry_kw)
        self._access = j["access_token"]
        self._expires = time.time() + float(j.get("expires_in", 3600))
        return self._access

    def _req(self, method: str, path: str, what: str, **kw) -> dict:
        def go():
            r = self.http.request(method, f"{API}/{path}", headers={"Authorization": f"Bearer {self._token()}"}, **kw)
            if r.status_code == 401:      # token revoked/expired early: refresh once on the next try
                self._access = None
            r.raise_for_status()
            return r.json() if r.content else {}
        return call_with_retries(go, what=what, attempts=3, **self._retry_kw)

    # ------------------------------------------------------------------ API
    def send(self, raw_message: bytes, thread_id: Optional[str] = None) -> str:
        body: dict[str, Any] = {"raw": base64.urlsafe_b64encode(raw_message).decode()}
        if thread_id:
            body["threadId"] = thread_id
        return self._req("POST", "messages/send", "gmail send", json=body).get("id", "")

    def list_unread(self, query: str = DEFAULT_QUERY, max_results: int = 25) -> list[str]:
        j = self._req("GET", "messages", "gmail list", params={"q": query, "maxResults": max_results})
        return [m["id"] for m in j.get("messages", [])]

    def get_message(self, msg_id: str) -> dict:
        j = self._req("GET", f"messages/{msg_id}", "gmail get", params={"format": "full"})
        payload = j.get("payload") or {}
        headers = [(h.get("name", ""), h.get("value", "")) for h in payload.get("headers", [])]
        parts: dict[str, list[str]] = {"text/plain": [], "text/html": []}
        _walk_parts(payload, parts)
        body = "\n".join(parts["text/plain"]).strip() or _strip_html("\n".join(parts["text/html"]))

        def h(name: str) -> str:
            for k, v in headers:
                if k.lower() == name.lower():
                    return v
            return ""
        return {"id": j.get("id", msg_id), "thread_id": j.get("threadId"), "headers": headers,
                "from": h("From"), "to": h("To"), "subject": h("Subject"), "message_id": h("Message-ID"),
                "date": h("Date"), "references": h("References"), "body": body[:MAX_BODY_CHARS],
                "label_ids": j.get("labelIds", [])}

    def _processed_label(self) -> str:
        if self._label_id:
            return self._label_id
        for lb in self._req("GET", "labels", "gmail labels").get("labels", []):
            if lb.get("name") == PROCESSED_LABEL:
                self._label_id = lb["id"]
                return self._label_id
        self._label_id = self._req("POST", "labels", "gmail create label", json={
            "name": PROCESSED_LABEL, "labelListVisibility": "labelShow",
            "messageListVisibility": "show"})["id"]
        return self._label_id

    def mark_processed(self, msg_id: str) -> None:
        self._req("POST", f"messages/{msg_id}/modify", "gmail mark processed",
                  json={"addLabelIds": [self._processed_label()], "removeLabelIds": ["UNREAD"]})
