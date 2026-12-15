"""Daily email report by hand.
  --preview  (default) build today's report, save it to logs/report_preview.html/.txt, send nothing
  --send     send it now to REPORT_TO (once per IST date; a second run says 'already_sent')"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.db import SessionLocal  # noqa: E402
from app.reporting.daily import build_report  # noqa: E402

if __name__ == "__main__":
    from app.scheduler.jobs import get_broker
    try:
        broker = get_broker()
    except Exception as e:  # noqa: BLE001
        print("no live prices:", e); broker = None
    with SessionLocal() as s:
        if "--send" in sys.argv:
            from app.reporting.send_daily import send_daily_report
            print(send_daily_report(s, broker=broker, force=True))
        else:
            rep = build_report(s, broker=broker)
            (ROOT / "logs").mkdir(exist_ok=True)
            (ROOT / "logs" / "report_preview.html").write_text(rep.html, encoding="utf-8")
            (ROOT / "logs" / "report_preview.txt").write_text(f"Subject: {rep.subject}\n\n{rep.text}", encoding="utf-8")
            print(f"Subject: {rep.subject}\n\n{rep.text}")
