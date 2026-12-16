"""ONE command to run Anchorline live on this computer:
    .venv\\Scripts\\python scripts\\run_live.py      (or double-click start.bat)

- refuses to start unless the Alpaca URL is the PAPER endpoint
- keeps Windows awake while it runs: system AND display (on this laptop's "Modern Standby" the computer
  goes to sleep when the screen turns off, so the screen must stay on). Closing the lid still sleeps it.
- watchdog: restarts the app (re-syncing with Alpaca first) after the computer slept, or if no scheduler
  job ran for 10 minutes; every restart is logged (dashboard) - see app/watchdog.py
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
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import assert_paper_only, get_settings  # noqa: E402

ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002


def keep_awake(on: bool) -> None:
    if os.name == "nt":
        flags = ES_CONTINUOUS | ((ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED) if on else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(flags)


class AppState:
    def __init__(self):
        self.proc = None
        self.started_at = datetime.now(timezone.utc)


def kill_tree(pid: int) -> None:
    """Stop the app and its child process (the venv launcher starts a second python)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30)
    else:
        os.kill(pid, 9)


def watchdog_loop(state: AppState, log, stop: threading.Event, settings) -> None:
    from app.db import SessionLocal
    from app.watchdog import decide, heartbeat_age_s, log_restart
    last = datetime.now(timezone.utc)
    while not stop.wait(60):
        try:
            keep_awake(True)  # re-assert every minute
            now = datetime.now(timezone.utc)
            with SessionLocal() as s:
                age = heartbeat_age_s(s, now)
            d = decide(now=now, last_tick=last, heartbeat_age=age, started_at=state.started_at)
            last = now
            if d.action == "restart" and state.proc is not None and state.proc.poll() is None:
                say(f"WATCHDOG: {d.reason}", log)
                with SessionLocal() as s:
                    log_restart(s, d, settings)
                kill_tree(state.proc.pid)
                state.started_at = now
        except Exception as e:  # noqa: BLE001 - the watchdog itself must never die
            say(f"watchdog check failed: {e}", log)


def say(msg: str, log) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} [supervisor] {msg}"
    print(line, flush=True)
    log.write(line + "\n")
    log.flush()


def main() -> int:
    assert_paper_only()
    s = get_settings()
    if not s.RUN_SCHEDULER:
        print("RUN_SCHEDULER is false on this machine: the trading system runs in the cloud (Render), so this "
              "laptop copy will NOT start. Only one copy may trade. Live dashboard: " + (s.DASHBOARD_PUBLIC_URL or ""))
        return 0
    (ROOT / "logs").mkdir(exist_ok=True)
    log = open(ROOT / "logs" / "anchorline.log", "a", encoding="utf-8")
    say(f"starting: RUN_SCHEDULER={s.RUN_SCHEDULER} TRADING_ENABLED={s.TRADING_ENABLED} DRY_RUN={s.DRY_RUN}", log)
    say("dashboard: http://localhost:8000  |  stop: Ctrl+C in this window", log)
    keep_awake(True)
    state, stop = AppState(), threading.Event()
    threading.Thread(target=watchdog_loop, args=(state, log, stop, s), daemon=True, name="watchdog").start()
    delay = 10
    cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000",
           "--log-level", "info"]
    try:
        while True:
            started = time.monotonic()
            proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    encoding="utf-8", errors="replace", bufsize=1)
            state.proc, state.started_at = proc, datetime.now(timezone.utc)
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
        stop.set()
        try:
            kill_tree(proc.pid)
            proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            pass
        return 0
    finally:
        keep_awake(False)


if __name__ == "__main__":
    raise SystemExit(main())
