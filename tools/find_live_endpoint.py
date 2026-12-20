#!/usr/bin/env python3
"""Helper script to discover which live-status endpoint path works on irctc.dev.

Usage:
    python tools/find_live_endpoint.py [train_no] [YYYY-MM-DD]

Reads IRCTC_API_KEY from environment or project-root .env file.
NEVER prints your API key.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))

CANDIDATE_PATHS = [
    "/api/v1/live/status?train_no={train_no}",
    "/api/v1/trains/{train_no}/live",
    "/api/v1/trains/{train_no}/status",
    "/api/v1/trains/{train_no}/live-status?date={date}",
    "/api/v1/trains/live?trainNo={train_no}&date={date}",
    "/api/v1/trains/status?trainNo={train_no}&date={date}",
    "/api/v1/live-status?trainNo={train_no}&date={date}",
    "/api/v1/train/{train_no}/live-status",
    "/api/v1/running-status?trainNo={train_no}&date={date}",
]


def _load_dotenv() -> None:
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def main() -> int:
    _load_dotenv()
    api_key = os.getenv("IRCTC_API_KEY", "").strip()
    if not api_key:
        print("IRCTC_API_KEY is not set. Add IRCTC_API_KEY=... to your .env file first.")
        return 1

    train_no = sys.argv[1] if len(sys.argv) > 1 else "12004"
    travel_date = sys.argv[2] if len(sys.argv) > 2 else datetime.now(IST).strftime("%Y-%m-%d")
    base_url = os.getenv("IRCTC_API_BASE", "https://api.irctc.dev").rstrip("/")

    print(f"Testing candidate live-status paths on {base_url} for train {train_no} ({travel_date})...")
    found_paths: list[str] = []

    for template in CANDIDATE_PATHS:
        path = template.replace("{train_no}", train_no).replace("{date}", travel_date)
        url = f"{base_url}{path}"
        req = urllib.request.Request(
            url,
            headers={"x-api-key": api_key, "User-Agent": "FogMode/3.0", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                status = resp.getcode()
                raw = resp.read().decode("utf-8", errors="replace")
                preview = raw[:220].replace("\n", " ")
                try:
                    parsed = json.loads(raw)
                    keys = list(parsed.keys())[:8] if isinstance(parsed, dict) else f"list[{len(parsed)}]"
                except Exception:
                    keys = "non-json"
                print(f"  [HTTP {status}] {template} -> keys={keys} | preview={preview}")
                if status == 200:
                    found_paths.append(template)
        except urllib.error.HTTPError as exc:
            print(f"  [HTTP {exc.code}] {template}")
        except Exception as exc:
            print(f"  [ERR]      {template} -> {type(exc).__name__}")

    print()
    if found_paths:
        print("Working live-status endpoint(s) found! Add this line to your .env file:")
        print(f"IRCTC_LIVE_PATH={found_paths[0]}")
        return 0
    print("No working live-status endpoint returned HTTP 200.")
    print("Fog Mode will honestly run in TIMETABLE ONLY mode (or use RAPIDAPI_KEY if configured).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
