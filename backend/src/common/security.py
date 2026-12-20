"""Input validation, PII masking, token generation, and lightweight IP rate limiting."""
from __future__ import annotations

import re
import secrets
import threading
import time
from collections import defaultdict, deque


_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
_PHONE_CLEAN_RE = re.compile(r"[^\d+]")


def generate_trip_token() -> str:
    """Return a URL-safe cryptographically random private trip token."""
    return secrets.token_urlsafe(18)


def validate_phone(raw: str) -> tuple[bool, str]:
    """Validate and normalize an Indian mobile or E.164 phone number.

    Returns (is_valid, normalized_or_error).
    """
    val = (raw or "").strip()
    if not val:
        return False, "Phone number is empty."
    if any(ch.isalpha() for ch in val):
        return False, "Phone number cannot contain letters."
    cleaned = _PHONE_CLEAN_RE.sub("", val)
    if cleaned.startswith("+"):
        digits = cleaned[1:]
        if not digits.isdigit() or not (10 <= len(digits) <= 15):
            return False, "Enter a valid phone number with country code (e.g. +919876543210)."
        return True, f"+{digits}"
    if cleaned.startswith("0") and len(cleaned) == 11:
        cleaned = cleaned[1:]
    if len(cleaned) == 10 and cleaned.isdigit():
        return True, f"+91{cleaned}"
    if len(cleaned) == 12 and cleaned.startswith("91") and cleaned.isdigit():
        return True, f"+{cleaned}"
    return False, "Enter a valid 10-digit Indian mobile number or international number with +."


def validate_email(raw: str) -> tuple[bool, str]:
    """Validate an email address."""
    val = (raw or "").strip()
    if not val:
        return False, "Email address is empty."
    if len(val) > 254 or not _EMAIL_RE.match(val):
        return False, "Enter a valid email address (e.g. name@example.com)."
    return True, val.lower()


def mask_contact(value: str | None) -> str:
    """Mask phone numbers, emails, or tokens before writing to logs."""
    if not value:
        return "<none>"
    s = str(value).strip()
    if "@" in s:
        local, _, domain = s.partition("@")
        prefix = local[:2] if len(local) >= 2 else "*"
        return f"{prefix}***@{domain}"
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 6:
        return f"***{digits[-4:]}"
    return "***"


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter per (client_ip, bucket)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, max_requests: int = 60, window_seconds: float = 60.0) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            if len(self._hits) > 1000:
                stale_keys = [k for k, dq in self._hits.items() if not dq or dq[-1] < cutoff]
                for k in stale_keys:
                    self._hits.pop(k, None)
            q = self._hits[key]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= max_requests:
                retry_after = max(1, int(window_seconds - (now - q[0])) + 1)
                return False, retry_after
            q.append(now)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


rate_limiter = SlidingWindowRateLimiter()
