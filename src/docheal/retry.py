"""Backoff for Gemini rate limits (the free tier hits them quickly)."""

from __future__ import annotations

import random
import re
import sys
import time

RETRYABLE = {429, 500, 502, 503, 504}


def retry_delay(error: Exception, attempt: int) -> float:
    """Use the server's RetryInfo delay when present, else exponential backoff."""
    hint = re.search(r"retryDelay['\"]?\s*:\s*['\"](\d+(?:\.\d+)?)s", str(getattr(error, "details", "")))
    if hint:
        return float(hint[1]) + 1.0
    return min(60.0, 4.0 * 2**attempt) + random.random()


def with_retry(call, attempts: int = 6, sleep=time.sleep):
    import httpx

    for attempt in range(attempts):
        try:
            return call()
        except Exception as exc:
            code = getattr(exc, "code", None)
            transient = code in RETRYABLE or isinstance(exc, httpx.TransportError)
            daily = "PerDay" in str(getattr(exc, "details", ""))  # waiting will not help
            if not transient or daily or attempt == attempts - 1:
                raise
            delay = min(retry_delay(exc, attempt), 120.0)
            print(f"Gemini API busy ({code}); retrying in {delay:.0f}s", file=sys.stderr)
            sleep(delay)
    raise AssertionError("unreachable")
