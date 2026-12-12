"""Shared retry helper: every external call goes through this (timeouts are set on the clients)."""
from __future__ import annotations

import logging
import time
from typing import Callable, Optional, TypeVar

T = TypeVar("T")
log = logging.getLogger(__name__)


class ExternalCallError(RuntimeError):
    """An external call failed after all retries (or with a non-retryable error)."""

    def __init__(self, what: str, cause: BaseException):
        super().__init__(f"{what} failed: {type(cause).__name__}: {cause}")
        self.what = what
        self.cause = cause


def http_status(exc: BaseException) -> Optional[int]:
    code = getattr(exc, "status_code", None)
    if code is None:
        resp = getattr(exc, "response", None) or getattr(getattr(exc, "http_error", None), "response", None)
        code = getattr(resp, "status_code", None)
    try:
        return int(code) if code is not None else None
    except (TypeError, ValueError):
        return None


def default_is_retryable(exc: BaseException) -> bool:
    status = http_status(exc)
    if status is not None:
        return status == 429 or status >= 500
    return True  # network errors, timeouts, connection resets...


def call_with_retries(fn: Callable[[], T], *, what: str, attempts: int = 4, base_delay: float = 1.0,
                      max_delay: float = 10.0, sleep: Callable[[float], None] = time.sleep,
                      is_retryable: Callable[[BaseException], bool] = default_is_retryable) -> T:
    last: Optional[BaseException] = None
    for i in range(1, attempts + 1):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            last = e
            if not is_retryable(e) or i == attempts:
                break
            delay = min(base_delay * 2 ** (i - 1), max_delay)
            log.warning("%s failed (attempt %d/%d): %s; retrying in %.1fs", what, i, attempts, e, delay)
            sleep(delay)
    assert last is not None
    raise ExternalCallError(what, last)
