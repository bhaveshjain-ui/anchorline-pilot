"""Emergency switch (works while the system keeps running):
    .venv\\Scripts\\python scripts\\emergency_stop.py            -> stop ALL new buys (sells/stops keep working)
    .venv\\Scripts\\python scripts\\emergency_stop.py --cancel   -> also cancel all open orders at Alpaca
    .venv\\Scripts\\python scripts\\emergency_stop.py --resume   -> allow buying again
Logged to run_log. Selling owned shares is always allowed by the risk guard.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import assert_paper_only  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import RunLog  # noqa: E402
from app.risk.guard import FLAG_TRADING_ENABLED, set_flag  # noqa: E402

if __name__ == "__main__":
    assert_paper_only()
    resume = "--resume" in sys.argv
    with SessionLocal() as s:
        set_flag(s, FLAG_TRADING_ENABLED, "true" if resume else "false")
        s.add(RunLog(job="emergency_stop", status="ok" if resume else "warning",
                     message="buying re-enabled by operator" if resume else "ALL NEW BUYS STOPPED by operator"))
        s.commit()
        if "--cancel" in sys.argv:
            from app.broker.alpaca import AlpacaBroker
            from app.execution.orders import cancel_open_orders
            print("cancelled orders:", cancel_open_orders(s, AlpacaBroker()))
    print("Buying is now", "ON" if resume else "OFF (sells, stop losses and the Friday sell-off keep working)")
