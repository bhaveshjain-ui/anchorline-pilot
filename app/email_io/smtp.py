"""Outgoing email. Gmail API (OAuth, GMAIL_TOKEN_JSON) when configured, else Gmail SMTP (App Password).
Every send is recorded in email_records.

A message is identified by a fixed Message-ID (e.g. the daily report's date), so a retry or a restart
never sends the same report twice. Wrong password / refused recipient are not retried."""
from __future__ import annotations

import logging
import smtplib
import ssl
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formatdate
from typing import Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import EmailRecord, RunLog
from app.retry import call_with_retries

log = logging.getLogger(__name__)
SMTP_HOST, SMTP_PORT, TIMEOUT_S = "smtp.gmail.com", 465, 30


class EmailNotConfigured(RuntimeError):
    pass


def _retryable(e: BaseException) -> bool:
    # bad login / refused recipient / bad sender will not fix themselves
    return not isinstance(e, (smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused,
                              smtplib.SMTPSenderRefused, EmailNotConfigured))


def _default_smtp(host: str, port: int, timeout: int):
    return smtplib.SMTP_SSL(host, port, timeout=timeout, context=ssl.create_default_context())


def send_email(session: Session, *, to: str, subject: str, text: str, html: Optional[str], message_id: str,
               kind: str, settings: Optional[Settings] = None,
               smtp_factory: Callable[..., object] = _default_smtp, sleep=None,
               in_reply_to: Optional[str] = None, references: Optional[str] = None,
               thread_id: Optional[str] = None, gmail=None) -> str:
    """Send once. Returns 'sent', or 'already_sent' if this message_id went out before.
    Raises on failure (after logging it), so the scheduler records the error."""
    s = settings or get_settings()
    rec = session.scalar(select(EmailRecord).where(EmailRecord.message_id == message_id))
    if rec is not None and rec.action_taken == "sent":
        return "already_sent"
    use_api = bool(gmail is not None or (s.GMAIL_TOKEN_JSON or "").strip())
    if not use_api and not (s.GMAIL_ADDRESS and s.GMAIL_APP_PASSWORD):
        session.add(RunLog(job=f"email.{kind}", status="error",
                           message="Email not sent: GMAIL_TOKEN_JSON (Gmail sign-in) is not set "
                                   "(nor the old GMAIL_ADDRESS / GMAIL_APP_PASSWORD)"))
        session.commit()
        raise EmailNotConfigured("GMAIL_TOKEN_JSON is not set (nor GMAIL_ADDRESS / GMAIL_APP_PASSWORD)")

    msg = EmailMessage()
    if s.GMAIL_ADDRESS:   # without it the Gmail API fills in the signed-in account itself
        msg["From"] = f"Anchorline Pilot <{s.GMAIL_ADDRESS}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = message_id
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = f"{references} {in_reply_to}".strip() if references else in_reply_to
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")

    if rec is None:
        rec = EmailRecord(direction="out", message_id=message_id, from_addr=s.GMAIL_ADDRESS, to_addr=to,
                          subject=subject, body=text, classification=kind, auth_passed=True,
                          action_taken="sending")
        session.add(rec)
    else:
        rec.subject, rec.body, rec.to_addr, rec.action_taken = subject, text, to, "sending"
    session.commit()

    kw = {"sleep": sleep} if sleep else {}
    if use_api:
        def go():
            from app.email_io.gmail_api import GmailClient
            client = gmail or GmailClient(s, sleep=sleep)
            client.send(msg.as_bytes(), thread_id=thread_id)   # the client retries network errors itself
        attempts = 1
    else:
        def go():
            with smtp_factory(SMTP_HOST, SMTP_PORT, TIMEOUT_S) as smtp:
                smtp.login(s.GMAIL_ADDRESS, s.GMAIL_APP_PASSWORD)
                smtp.send_message(msg)
        attempts = 3
    try:
        call_with_retries(go, what=f"send {kind} email", attempts=attempts, is_retryable=_retryable, **kw)
    except Exception as e:
        rec.action_taken = f"failed: {type(e).__name__}"
        # never store the password; the SMTP error text does not contain it
        session.add(RunLog(job=f"email.{kind}", status="error", message=f"Email to {to} failed: {type(e).__name__}: {e}"[:2000]))
        session.commit()
        raise
    rec.action_taken = "sent"
    rec.received_or_sent_at = datetime.now(timezone.utc)
    session.add(RunLog(job=f"email.{kind}", status="ok", message=f"Sent to {to}: {subject}"[:2000]))
    session.commit()
    return "sent"
