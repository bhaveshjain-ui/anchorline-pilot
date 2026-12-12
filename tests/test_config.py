import pytest

from app.config import PAPER_BASE_URL, LiveTradingForbidden, Settings, assert_paper_only


def test_config_loads_with_safe_defaults():
    s = Settings(_env_file=None)
    assert s.ALPACA_BASE_URL == PAPER_BASE_URL
    assert s.REPORT_TO == "squad_1@pg27.mesaschool.co"
    assert s.AUTHORISED_SENDER == "squad_1@pg27.mesaschool.co"
    assert s.TRADING_ENABLED is False and s.DRY_RUN is True
    assert str(s.PILOT_START) == "2026-12-14" and str(s.PILOT_END) == "2026-12-18"


def test_paper_guard_accepts_paper():
    assert_paper_only(Settings(_env_file=None, ALPACA_BASE_URL=PAPER_BASE_URL))


@pytest.mark.parametrize("url", [
    "https://api.alpaca.markets",
    "https://api.alpaca.markets/",
    "https://paper-api.alpaca.markets.evil.com",
    "http://paper-api.alpaca.markets",
    "",
])
def test_paper_guard_raises_on_live_or_other(url):
    with pytest.raises(LiveTradingForbidden):
        assert_paper_only(Settings(_env_file=None, ALPACA_BASE_URL=url))
