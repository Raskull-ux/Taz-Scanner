"""Heartbeat, health check, silent data failure and replay. Offline, no keys."""
import importlib.util
import json
import os
import sys
import types
from datetime import datetime, timezone

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ET = __import__("zoneinfo").ZoneInfo("America/New_York")


def _load(name):
    sys.modules.setdefault("yfinance", types.ModuleType("yfinance"))
    spec = importlib.util.spec_from_file_location(f"taz2_{name}", os.path.join(HERE, f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


scanner = _load("scanner")
taz_run = _load("taz_run")
health = _load("health")
replay = _load("replay_scanner")


def et(*a):
    return datetime(*a, tzinfo=ET).astimezone(timezone.utc)


def stamp(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# --- silent failures -------------------------------------------------------------
def test_empty_data_source_is_a_failure_not_a_quiet_market():
    assert scanner.data_ok(0, 200) is False
    assert scanner.data_ok(99, 200) is False
    assert scanner.data_ok(190, 200) is True
    assert scanner.data_ok(0, 0) is True


def test_run_step_records_crash_and_skip():
    problems = []
    out = taz_run.run_step([sys.executable, "-c", "import sys; print('[]'); sys.exit(2)"], problems, "scanner")
    assert out.strip() == "[]" and problems[0].startswith("scanner: exited 2")
    problems = []
    taz_run.run_step([sys.executable, "-c",
                      "import sys; print('[skip] news: no credential', file=sys.stderr); print('[]')"],
                     problems, "news")
    assert problems == ["news: [skip] news: no credential"]
    problems = []
    taz_run.run_step([sys.executable, "-c", "print('[]')"], problems, "calendar")
    assert problems == []


def test_heartbeat_keeps_last_good_run(tmp_path):
    path = str(tmp_path / "last_run.json")
    taz_run.write_last_run("daily", {"finished_utc": "2026-12-10T21:20:00Z", "ok": True, "problems": []}, path)
    taz_run.write_last_run("daily", {"finished_utc": "2026-12-11T21:20:00Z", "ok": False,
                                     "problems": ["scanner: exited 2"]}, path)
    rec = json.load(open(path))["daily"]
    assert rec["ok"] is False and rec["last_ok_utc"] == "2026-12-10T21:20:00Z"


# --- health check ------------------------------------------------------------------
def test_daily_due_skips_weekends_and_waits_for_grace():
    assert health.daily_due_since(et(2026, 12, 10, 18, 0)).date().isoformat() == "2026-12-09"
    assert health.daily_due_since(et(2026, 12, 10, 19, 30)).date().isoformat() == "2026-12-10"
    assert health.daily_due_since(et(2026, 12, 13, 12, 0)).date().isoformat() == "2026-12-11"  # Sunday


def test_health_flags_stale_daily_failed_run_and_missing_hourly():
    good = {"daily": {"ok": True, "finished_utc": stamp(et(2026, 12, 10, 16, 20)),
                      "last_ok_utc": stamp(et(2026, 12, 10, 16, 20))}}
    assert health.check(good, et(2026, 12, 10, 21, 0)) == []
    assert "expected one after" in health.check(good, et(2026, 12, 11, 20, 0))[0]
    bad = {"daily": dict(good["daily"], ok=False, problems=["scanner: exited 2"])}
    assert "had problems: scanner: exited 2" in health.check(bad, et(2026, 12, 10, 21, 0))[0]
    with_hourly = dict(good, hourly={"ok": True, "last_ok_utc": stamp(et(2026, 12, 11, 11, 0)),
                                     "finished_utc": stamp(et(2026, 12, 11, 11, 0))})
    assert health.check(with_hourly, et(2026, 12, 11, 12, 0)) == []
    assert any(p.startswith("hourly:") for p in health.check(with_hourly, et(2026, 12, 11, 13, 0)))
    assert health.check(with_hourly, et(2026, 12, 11, 18, 0)) == []   # after hours: no hourly expected


# --- replay ------------------------------------------------------------------------
def _bars(n=140, seed=3):
    rng = np.random.default_rng(seed)
    close = 100 * np.cumprod(1 + rng.normal(0, 0.02, n))
    opn = close * (1 + rng.normal(0, 0.01, n))
    high = np.maximum(opn, close) * (1 + abs(rng.normal(0, 0.01, n)))
    low = np.minimum(opn, close) * (1 - abs(rng.normal(0, 0.01, n)))
    vol = rng.integers(1_000_000, 3_000_000, n).astype(float)
    vol[100] *= 5
    idx = pd.bdate_range("2026-01-02", periods=n)
    return pd.DataFrame({"Open": opn, "High": high, "Low": low, "Close": close, "Volume": vol}, index=idx)


def test_replay_matches_a_fresh_scan_on_each_day_no_lookahead():
    df = _bars()
    rows = replay.replay_symbol(df, "TEST")
    assert rows, "synthetic data should fire some signals"
    for day in sorted({r["date"] for r in rows})[:15]:
        cut = df.loc[:day]
        fresh = {s["signal"] for s in scanner.detect(scanner.add_indicators(cut), "TEST", "daily")}
        assert fresh == {r["signal"] for r in rows if r["date"] == day}


def test_forward_moves_and_summary():
    df = _bars()
    rows = replay.replay_symbol(df, "TEST")
    r = rows[0]
    i = list(df.index.strftime("%Y-%m-%d")).index(r["date"])
    assert abs(r["ret_3d"] - (df["Close"].iloc[i + 3] / df["Close"].iloc[i] - 1)) < 1e-12
    assert rows[-1]["ret_5d"] is None or rows[-1]["date"] < df.index[-5].strftime("%Y-%m-%d")
    table = replay.summarize(rows)
    assert table["count"].sum() == len(rows)
    spike = table[table["signal"] == "volume_spike"]
    assert spike.empty or spike["right_1d"].isna().all()
    assert "| signal |" in replay.md_table(table)


def test_csv_replay_end_to_end(tmp_path, capsys):
    df = _bars().reset_index().rename(columns={"index": "Date"})
    df["Ticker"] = "TEST"
    path = tmp_path / "bars.csv"
    df.to_csv(path, index=False)
    sys.argv = ["replay_scanner.py", "--csv", str(path), "--out", str(tmp_path / "s.md")]
    assert replay.main() == 0
    assert "Daily scanner replay: 1 tickers" in (tmp_path / "s.md").read_text()


def test_orchestrator_fails_loudly_when_the_scan_fails(tmp_path):
    import subprocess
    (tmp_path / "taz_run.py").write_text(open(os.path.join(HERE, "taz_run.py")).read())
    (tmp_path / "scanner.py").write_text(
        "import sys;print('[]');print('[error] only 0 of 200 tickers returned data', file=sys.stderr);sys.exit(2)")
    (tmp_path / "discord_post.py").write_text("import sys;sys.stdin.read()")
    p = subprocess.run([sys.executable, str(tmp_path / "taz_run.py"), "--timeframe", "daily",
                        "--webhook-id", "1"], capture_output=True, text=True)
    assert p.returncode == 1
    rec = json.load(open(tmp_path / ".state" / "last_run.json"))["daily"]
    assert rec["ok"] is False and rec["last_ok_utc"] is None
    assert rec["problems"][0].startswith("scanner: exited 2")
