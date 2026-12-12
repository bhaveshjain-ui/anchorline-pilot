from decimal import Decimal

from sqlalchemy import func, select

from app.models import Family, RuleSet, Source
from app.rules import get_active_rules
from scripts.init_db import seed


def test_seed_is_idempotent(session):
    seed(session)
    seed(session)
    assert session.scalar(select(func.count()).select_from(RuleSet)) == 1
    assert session.scalar(select(func.count()).select_from(Family)) == 14
    assert session.scalar(select(func.count()).select_from(Source)) == 5
    assert session.scalar(select(func.count()).select_from(RuleSet).where(RuleSet.active.is_(True))) == 1


def test_families_sum_to_100(session):
    seed(session)
    total = sum(Decimal(str(f.ownership_pct)) for f in session.scalars(select(Family)))
    assert total == Decimal("100.00")


def test_get_active_rules_returns_v1(session):
    seed(session)
    rules = get_active_rules(session)
    assert rules.version == 1
    assert rules.max_position_pct == 10
    assert rules.max_holding_trading_days == 3
    assert rules.allow_short is False and rules.allow_margin is False
    assert rules.min_completed_trades_target == 20


def test_source_trust_seeded(session):
    seed(session)
    sec = session.scalar(select(Source).where(Source.name == "SEC EDGAR 8-K"))
    assert sec.trust_score == 0.80 and sec.initial_trust == 0.80


def test_alembic_migration_matches_models(tmp_path):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy import create_engine

    from app.db import Base
    from scripts.init_db import run_migrations

    url = f"sqlite:///{(tmp_path / 'm.db').as_posix()}"
    run_migrations(url)
    engine = create_engine(url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    engine.dispose()
    assert diff == []
