"""ONE command to run Anchorline live on this computer:
    .venv\\Scripts\\python scripts\\run_live.py      (or double-click start.bat)

- refuses to start unless the Alpaca URL is the PAPER endpoint
- keeps Windows awake while it runs (SetThreadExecutionState; the screen may still turn off)
- runs the web app (dashboard at http://localhost:8000) with the scheduler inside it
- restarts it automatically if it crashes (10 s, growing to 60 s between attempts)
- logs to logs/anchorline.log
Stop: press Ctrl+C in this window (or close the window).
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import assert_paper_only, get_settings  # noqa: E402

ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001


def keep_awake(on: bool) -> None:
    if os.name == "nt":
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))


def say(msg: str, log) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} [supervisor] {msg}"
    print(line, flush=True)
    log.write(line + "\n")
    log.flush()


def main() -> int:
    assert_paper_only()
    s = get_settings()
    (ROOT / "logs").mkdir(exist_ok=True)
    log = open(ROOT / "logs" / "anchorline.log", "a", encoding="utf-8")
    say(f"starting: RUN_SCHEDULER={s.RUN_SCHEDULER} TRADING_ENABLED={s.TRADING_ENABLED} DRY_RUN={s.DRY_RUN}", log)
    say("dashboard: http://localhost:8000  |  stop: Ctrl+C in this window", log)
    keep_awake(True)
    delay = 10
    cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000",
           "--log-level", "info"]
    try:
        while True:
            started = time.monotonic()
            proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    encoding="utf-8", errors="replace", bufsize=1)
            for line in proc.stdout:  # mirror the app's output to the window and the log file
                print(line, end="", flush=True)
                log.write(line)
                log.flush()
            code = proc.wait()
            delay = 10 if time.monotonic() - started > 300 else min(delay * 2, 60)
            say(f"app exited with code {code}; restarting in {delay}s (Ctrl+C to stop)", log)
            time.sleep(delay)
    except KeyboardInterrupt:
        say("stopping (Ctrl+C)", log)
        try:
            proc.terminate()
            proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            pass
        return 0
    finally:
        keep_awake(False)


if __name__ == "__main__":
    raise SystemExit(main())
