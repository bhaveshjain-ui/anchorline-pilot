"""Push the dashboard to the public Vercel site once, or every 2 minutes with --loop.
The scheduler does this by itself after a restart (job "publish"); --loop is only for a system that was
started before that job existed. Read-only: never places orders."""
from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import SessionLocal  # noqa: E402
from app.reporting.publish import publish_dashboard  # noqa: E402

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    while True:
        try:
            with SessionLocal() as s:
                print(time.strftime("%H:%M:%S"), "published" if publish_dashboard(s) else "PUBLISH_URL/SECRET not set", flush=True)
        except Exception as e:  # noqa: BLE001
            print(time.strftime("%H:%M:%S"), "publish failed:", e, flush=True)
        if "--loop" not in sys.argv:
            break
        time.sleep(120)
