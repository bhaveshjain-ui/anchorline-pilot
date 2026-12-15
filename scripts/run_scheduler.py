"""Run the trading scheduler headless (blocking). Production usually runs it inside the web app
(RUN_SCHEDULER=true + uvicorn app.main:app). Ctrl+C to stop."""
from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import assert_paper_only  # noqa: E402
from app.scheduler.runner import build_scheduler  # noqa: E402

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    assert_paper_only()
    s = build_scheduler()
    s.start()
    for j in s.get_jobs():
        print(f"{j.id:<22} next: {j.next_run_time}")
    try:
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        s.shutdown()
