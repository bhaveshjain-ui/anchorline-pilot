"""SQLAlchemy ORM models. All timestamps are stored in UTC."""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Optional

from sqlalchemy import JSON, UniqueConstraint, TypeDecorator, Boolean, Date, DateTime, Float, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Always stores UTC and always returns tz-aware UTC (SQLite would otherwise drop the offset silently)."""
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        value = value.astimezone(timezone.utc)
        return value.replace(tzinfo=None) if dialect.name == "sqlite" else value

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class Source(TimestampMixin, Base):
    __tablename__ = "sources"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    type: Mapped[str] = mapped_column(String(20), nullable=False)  # news_api|sec_filing|press_wire|other
    url: Mapped[Optional[str]] = mapped_column(String(500))
    initial_trust: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    trust_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    wins: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    losses: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    neutrals: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # How to fetch it (app/news/fetchers.py registry key) + fetcher settings (feed URLs, limits...).
    fetcher: Mapped[Optional[str]] = mapped_column(String(32))  # alpaca_news|sec_8k|rss
    config: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    last_fetched_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    last_status: Mapped[Optional[str]] = mapped_column(String(16))  # ok|error
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    last_count: Mapped[Optional[int]] = mapped_column(Integer)


class NewsItem(TimestampMixin, Base):
    __tablename__ = "news_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"), nullable=False, index=True)
    url: Mapped[str] = mapped_column(String(1000), unique=True, nullable=False)
    headline: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[Optional[str]] = mapped_column(Text)
    published_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), index=True)
    symbols: Mapped[list[str]] = mapped_column(JSON, default=list)
    raw: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    content_hash: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    no_stock: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # no clear tradable stock
    suspicious: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # looks like prompt injection
    source: Mapped[Source] = relationship()


class Signal(TimestampMixin, Base):
    __tablename__ = "signals"
    id: Mapped[int] = mapped_column(primary_key=True)
    news_item_id: Mapped[int] = mapped_column(ForeignKey("news_items.id"), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    direction: Mapped[str] = mapped_column(String(8), nullable=False)  # long|skip
    event_type: Mapped[Optional[str]] = mapped_column(String(64))
    confidence: Mapped[Optional[float]] = mapped_column(Float)
    expected_move_pct: Mapped[Optional[float]] = mapped_column(Float)
    holding_days: Mapped[Optional[int]] = mapped_column(Integer)
    thesis: Mapped[Optional[str]] = mapped_column(Text)
    key_facts: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    risks: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    final_score: Mapped[Optional[float]] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), default="new", nullable=False)  # new|traded|rejected|expired
    rejection_reason: Mapped[Optional[str]] = mapped_column(Text)
    news_item: Mapped[NewsItem] = relationship()


class Trade(TimestampMixin, Base):
    __tablename__ = "trades"
    id: Mapped[int] = mapped_column(primary_key=True)
    signal_id: Mapped[Optional[int]] = mapped_column(ForeignKey("signals.id"), index=True)
    symbol: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    qty: Mapped[float] = mapped_column(Numeric(18, 6), nullable=False)
    entry_price: Mapped[Optional[float]] = mapped_column(Numeric(18, 6))
    entry_time: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    exit_price: Mapped[Optional[float]] = mapped_column(Numeric(18, 6))
    exit_time: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    reason_text: Mapped[str] = mapped_column(Text, nullable=False)
    news_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    source_id: Mapped[Optional[int]] = mapped_column(ForeignKey("sources.id"))
    source_trust_at_entry: Mapped[Optional[float]] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)  # pending|open|closed|cancelled
    realized_pnl: Mapped[Optional[float]] = mapped_column(Numeric(18, 4))
    realized_pnl_pct: Mapped[Optional[float]] = mapped_column(Float)
    exit_reason: Mapped[Optional[str]] = mapped_column(Text)
    deadline_date: Mapped[Optional[date]] = mapped_column(Date)
    rule_set_version: Mapped[Optional[int]] = mapped_column(Integer)
    peak_price: Mapped[Optional[float]] = mapped_column(Numeric(18, 6))  # highest price seen while open (trailing stop)
    orders: Mapped[list["OrderRecord"]] = relationship(back_populates="trade")


class OrderRecord(TimestampMixin, Base):
    __tablename__ = "order_records"
    id: Mapped[int] = mapped_column(primary_key=True)
    trade_id: Mapped[Optional[int]] = mapped_column(ForeignKey("trades.id"), index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)  # buy|sell
    alpaca_order_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    client_order_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    status: Mapped[Optional[str]] = mapped_column(String(32))
    qty: Mapped[Optional[float]] = mapped_column(Numeric(18, 6))
    filled_qty: Mapped[Optional[float]] = mapped_column(Numeric(18, 6))
    filled_avg_price: Mapped[Optional[float]] = mapped_column(Numeric(18, 6))
    submitted_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    filled_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    raw: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    trade: Mapped[Optional[Trade]] = relationship(back_populates="orders")


class EmailRecord(TimestampMixin, Base):
    __tablename__ = "email_records"
    id: Mapped[int] = mapped_column(primary_key=True)
    direction: Mapped[str] = mapped_column(String(4), nullable=False)  # in|out
    message_id: Mapped[str] = mapped_column(String(500), unique=True, nullable=False)
    from_addr: Mapped[Optional[str]] = mapped_column(String(320))
    to_addr: Mapped[Optional[str]] = mapped_column(String(1000))
    subject: Mapped[Optional[str]] = mapped_column(Text)
    body: Mapped[Optional[str]] = mapped_column(Text)
    received_or_sent_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    classification: Mapped[Optional[str]] = mapped_column(String(64))
    auth_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    action_taken: Mapped[Optional[str]] = mapped_column(Text)


class RuleSet(TimestampMixin, Base):
    __tablename__ = "rule_sets"
    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, unique=True, nullable=False)
    rules: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    effective_from: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)
    changed_by_email_id: Mapped[Optional[int]] = mapped_column(ForeignKey("email_records.id"))
    change_summary: Mapped[Optional[str]] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)


class CostLedger(TimestampMixin, Base):
    __tablename__ = "cost_ledger"
    id: Mapped[int] = mapped_column(primary_key=True)
    date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(16), nullable=False)  # llm|hosting|data|other
    description: Mapped[Optional[str]] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    usd: Mapped[float] = mapped_column(Numeric(12, 6), default=0, nullable=False)


class Family(TimestampMixin, Base):
    __tablename__ = "families"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    ownership_pct: Mapped[float] = mapped_column(Numeric(6, 2), nullable=False)
    contact_name: Mapped[Optional[str]] = mapped_column(String(200))


class EquitySnapshot(Base):
    __tablename__ = "equity_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False, index=True)
    equity: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    cash: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    positions_value: Mapped[float] = mapped_column(Numeric(18, 4), nullable=False)
    spy_price: Mapped[Optional[float]] = mapped_column(Numeric(18, 6))


class LearningLog(Base):
    __tablename__ = "learning_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"), nullable=False, index=True)
    trade_id: Mapped[Optional[int]] = mapped_column(ForeignKey("trades.id"))
    old_trust: Mapped[float] = mapped_column(Float, nullable=False)
    new_trust: Mapped[float] = mapped_column(Float, nullable=False)
    explanation: Mapped[Optional[str]] = mapped_column(Text)


class RunLog(Base):
    __tablename__ = "run_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False, index=True)
    job: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False)  # ok|error|skipped
    message: Mapped[Optional[str]] = mapped_column(Text)


class SystemFlag(TimestampMixin, Base):
    __tablename__ = "system_flags"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    value: Mapped[Optional[str]] = mapped_column(Text)


class RiskDecision(Base):
    """Every yes/no from the risk guard, with its reasons. Written by app/risk only."""
    __tablename__ = "risk_decisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # buy|sell|trim|banned_exit|kill_switch
    symbol: Mapped[Optional[str]] = mapped_column(String(16), index=True)
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False)
    requested_qty: Mapped[Optional[float]] = mapped_column(Numeric(18, 6))
    approved_qty: Mapped[Optional[float]] = mapped_column(Numeric(18, 6))
    requested_notional: Mapped[Optional[float]] = mapped_column(Numeric(18, 4))
    approved_notional: Mapped[Optional[float]] = mapped_column(Numeric(18, 4))
    reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    signal_id: Mapped[Optional[int]] = mapped_column(ForeignKey("signals.id"))
    rule_set_version: Mapped[Optional[int]] = mapped_column(Integer)
    context: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    # Set when an approved decision is bound to exactly one broker order (see app/risk/approval.py).
    client_order_id: Mapped[Optional[str]] = mapped_column(String(64))
    __table_args__ = (UniqueConstraint("client_order_id", name="uq_risk_decisions_client_order_id"),)


class EconomicEvent(TimestampMixin, Base):
    """Scheduled macro releases. BACKGROUND ONLY: never a reason to trade on their own."""
    __tablename__ = "economic_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    event_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    time_et: Mapped[Optional[str]] = mapped_column(String(8))
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    agency: Mapped[Optional[str]] = mapped_column(String(100))
    importance: Mapped[str] = mapped_column(String(10), default="medium", nullable=False)  # low|medium|high
    url: Mapped[Optional[str]] = mapped_column(String(500))
    note: Mapped[Optional[str]] = mapped_column(Text)
    __table_args__ = (UniqueConstraint("event_date", "name", name="uq_economic_event_date_name"),)
