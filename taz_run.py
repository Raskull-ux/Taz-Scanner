#!/usr/bin/env python3
"""taz-scanner orchestrator: scan, dedupe against seen state, deliver new items.

Runs the scanner (and optionally news/calendar feeds), filters out anything
already delivered, and posts only NEW items to Discord. State lives in
.state/seen.json next to this script; entries older than 72h are pruned.

Nothing secret lives here: the Finnhub key and Discord webhook token travel
as vault surrogates inside news.py / calendar.py / discord_post.py.

Every real run (not --dry-run) writes .state/last_run.json: when it ran, the
counts, and any problem (a feed that crashed, timed out, skipped for a missing
credential, or a failed Discord post). A run with a problem exits 1.
health.py reads that file and says whether the scheduled runs are happening.

Usage:
    taz_run.py --timeframe hourly [--news-minutes 70] [--dry-run]
    taz_run.py --timeframe daily --calendar [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_STATE_DIR = os.path.join(_HERE, ".state")
_SEEN_FILE = os.path.join(_STATE_DIR, "seen.json")
_SEEN_TTL = 72 * 3600  # forget seen items after 3 days
_VENV_PY = os.path.join(_HERE, ".venv", "bin", "python")
_PY = _VENV_PY if os.path.exists(_VENV_PY) else sys.executable


_LAST_RUN_FILE = os.path.join(_STATE_DIR, "last_run.json")


def run_step(args: list[str], problems: list[str], label: str, **kw) -> str:
    """Run one feed. A crash, a timeout, a nonzero exit or a [skip] (missing credential,
    API error) is recorded in problems instead of passing silently as 'nothing new'."""
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=900, **kw)
    except (OSError, subprocess.TimeoutExpired) as exc:
        problems.append(f"{label}: did not finish ({type(exc).__name__})")
        print(f"[warn] {label}: {exc}", file=sys.stderr)
        return ""
    sys.stderr.write(p.stderr)
    if p.returncode != 0:
        problems.append(f"{label}: exited {p.returncode}: {p.stderr.strip()[-200:]}")
    elif "[skip]" in p.stderr:
        line = next(l for l in p.stderr.splitlines() if "[skip]" in l)
        problems.append(f"{label}: {line.strip()[:200]}")
    return p.stdout


def write_last_run(timeframe: str, record: dict, path: str = _LAST_RUN_FILE) -> None:
    """Heartbeat for health.py: one record per timeframe, newest run wins.
    Also keeps the time of the last run that had no problems."""
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    prev = data.get(timeframe, {}) if isinstance(data.get(timeframe), dict) else {}
    record = dict(record)
    record["last_ok_utc"] = record["finished_utc"] if record["ok"] else prev.get("last_ok_utc")
    data[timeframe] = record
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def load_seen() -> dict:
    try:
        with open(_SEEN_FILE) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    now = time.time()
    return {
        k: {sk: sv for sk, sv in v.items() if now - sv < _SEEN_TTL}
        for k, v in data.items() if isinstance(v, dict)
    }


def save_seen(seen: dict) -> None:
    os.makedirs(_STATE_DIR, exist_ok=True)
    tmp = _SEEN_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(seen, f)
    os.replace(tmp, _SEEN_FILE)


def sig_key(s: dict) -> str:
    return "|".join(str(s.get(k, "")) for k in
                    ("ticker", "timeframe", "signal", "bar_time"))


def main() -> int:
    ap = argparse.ArgumentParser(description="taz-scanner orchestrator")
    ap.add_argument("--timeframe", required=True, choices=["hourly", "4h", "daily"])
    ap.add_argument("--limit", type=int, default=0,
                    help="scan only first N tickers (testing)")
    ap.add_argument("--news-minutes", type=int, default=0,
                    help="also fetch news from last N minutes")
    ap.add_argument("--calendar", action="store_true",
                    help="also fetch earnings calendar (today + tomorrow)")
    ap.add_argument("--webhook-id", default=os.environ.get("DISCORD_WEBHOOK_ID"),
                    help="Discord webhook ID (not secret)")
    ap.add_argument("--dry-run", action="store_true",
                    help="print payload instead of posting to Discord")
    args = ap.parse_args()

    seen = load_seen()
    now = time.time()
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    new_signals, new_news, new_events = [], [], []
    problems: list[str] = []
    counts = {"signals": 0, "news": 0, "events": 0}

    # 1. scan
    scan_cmd = [_PY, os.path.join(_HERE, "scanner.py"),
                "--timeframe", args.timeframe]
    if args.limit:
        scan_cmd += ["--limit", str(args.limit)]
    out = run_step(scan_cmd, problems, "scanner")
    try:
        signals = json.loads(out or "[]")
        if isinstance(signals, dict):
            signals = signals.get("signals", [])
    except ValueError:
        problems.append("scanner: output was not valid JSON")
        signals = []
    counts["signals"] = len(signals)
    seen_sigs = seen.setdefault("signals", {})
    for s in signals:
        k = sig_key(s)
        if k not in seen_sigs:
            seen_sigs[k] = now
            new_signals.append(s)
    print(f"[info] {len(signals)} signals, {len(new_signals)} new",
          file=sys.stderr)

    # 2. news
    if args.news_minutes:
        out = run_step([_PY, os.path.join(_HERE, "news.py"),
                        "--minutes", str(args.news_minutes)], problems, "news")
        try:
            items = json.loads(out or "[]")
        except ValueError:
            problems.append("news: output was not valid JSON")
            items = []
        counts["news"] = len(items)
        seen_news = seen.setdefault("news", {})
        for n in items:
            k = n.get("url") or n.get("headline", "")
            if k and k not in seen_news:
                seen_news[k] = now
                new_news.append(n)
        print(f"[info] {len(items)} headlines, {len(new_news)} new",
              file=sys.stderr)

    # 3. earnings calendar
    if args.calendar:
        out = run_step([_PY, os.path.join(_HERE, "calendar.py")], problems, "calendar")
        try:
            payload = json.loads(out or "{}")
            events = payload.get("events", payload) if isinstance(payload, dict) \
                else payload
        except ValueError:
            problems.append("calendar: output was not valid JSON")
            events = []
        counts["events"] = len(events)
        seen_ev = seen.setdefault("events", {})
        for e in events:
            k = f"{e.get('symbol')}|{e.get('date')}"
            if k not in seen_ev:
                seen_ev[k] = now
                new_events.append(e)
        print(f"[info] {len(events)} earnings events, {len(new_events)} new",
              file=sys.stderr)

    combined = {"signals": new_signals, "news": new_news, "events": new_events}
    posted, rc = False, 0
    if not (new_signals or new_news or new_events):
        if not args.dry_run:
            save_seen(seen)  # still prunes old entries
        print("[info] nothing new — skipping Discord post", file=sys.stderr)
    else:
        post_cmd = [_PY, os.path.join(_HERE, "discord_post.py")]
        if args.webhook_id:
            post_cmd += ["--webhook-id", args.webhook_id]
        if args.dry_run:
            post_cmd += ["--dry-run"]
        p = subprocess.run(post_cmd, input=json.dumps(combined), capture_output=True,
                           text=True, timeout=300)
        sys.stdout.write(p.stdout)
        sys.stderr.write(p.stderr)
        rc = p.returncode
        # Only remember items once they really reached Discord. A dry run or a
        # failed post leaves them unseen, so the next run delivers them.
        if rc == 0 and not args.dry_run:
            save_seen(seen)
            posted = True
        elif rc != 0:
            problems.append(f"discord: post failed (exit {rc}); items stay unseen and will be retried")
            print("[warn] Discord post failed; items stay unseen and will be retried",
                  file=sys.stderr)

    if not args.dry_run:
        write_last_run(args.timeframe, {
            "started_utc": started,
            "finished_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "ok": not problems,
            "counts": counts,
            "new": {"signals": len(new_signals), "news": len(new_news), "events": len(new_events)},
            "posted": posted,
            "problems": problems,
        })
    for line in problems:
        print(f"[problem] {line}", file=sys.stderr)
    # A failed feed fails the run, so whatever starts this job can see it.
    return rc or (1 if problems else 0)


if __name__ == "__main__":
    raise SystemExit(main())
