#!/usr/bin/env python3
"""Is the scanner actually running? Reads .state/last_run.json written by taz_run.py.

    python health.py            # prints a report, exits 1 if something needs a look

Flags:
  - the newest run of any timeframe had a problem (feed crashed, skipped for a
    missing credential, data source returned nothing, Discord post failed)
  - no good daily run since the last weekday close (checked from 3 hours after 4:15 PM ET)
  - during market hours on a weekday, no good hourly run in the last 90 minutes
    (only once an hourly run has ever been recorded)

Reads one local file. No network, no keys, posts nothing. Market holidays are
not built in, so a holiday with no runs can show up as a false alarm.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
_HERE = os.path.dirname(os.path.abspath(__file__))
LAST_RUN_FILE = os.path.join(_HERE, ".state", "last_run.json")

DAILY_DUE = time(16, 15)
DAILY_GRACE = timedelta(hours=3)
HOURLY_MAX_GAP = timedelta(minutes=90)
MARKET_HOURS = (time(10, 30), time(16, 30))   # first hourly bar finishes 10:30


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def daily_due_since(now: datetime) -> datetime:
    """The latest weekday 4:15 PM ET whose grace period has passed."""
    d = (now - DAILY_GRACE).astimezone(ET)
    day = d.date() if d.time() >= DAILY_DUE else d.date() - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return datetime.combine(day, DAILY_DUE, tzinfo=ET)


def check(state: dict, now: datetime) -> list[str]:
    problems = []
    for tf, rec in sorted(state.items()):
        if isinstance(rec, dict) and not rec.get("ok", False):
            detail = "; ".join(rec.get("problems") or []) or "no detail recorded"
            problems.append(f"{tf}: last run ({rec.get('finished_utc')}) had problems: {detail}")

    daily = state.get("daily") or {}
    due = daily_due_since(now)
    last_ok = _parse(daily.get("last_ok_utc"))
    if last_ok is None:
        problems.append("daily: no good daily run recorded yet")
    elif last_ok < due:
        problems.append(f"daily: last good run {last_ok.astimezone(ET):%a %b %d %I:%M %p} ET, "
                        f"expected one after {due:%a %b %d %I:%M %p} ET")

    hourly = state.get("hourly")
    local = now.astimezone(ET)
    if isinstance(hourly, dict) and local.weekday() < 5 \
            and MARKET_HOURS[0] <= local.time() <= MARKET_HOURS[1]:
        h_ok = _parse(hourly.get("last_ok_utc"))
        if h_ok is None or now - h_ok > HOURLY_MAX_GAP:
            when = f"{h_ok.astimezone(ET):%I:%M %p} ET" if h_ok else "never"
            problems.append(f"hourly: no good hourly run in the last 90 minutes (last: {when})")
    return problems


def load(path: str = LAST_RUN_FILE) -> dict:
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def main() -> int:
    now = datetime.now(timezone.utc)
    problems = check(load(), now)
    print(f"taz-scanner health, {now.astimezone(ET):%a %b %d %I:%M %p} ET")
    for p in problems or ["all good"]:
        print(f"- {p}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
