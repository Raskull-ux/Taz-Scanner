"""Tests for the Dec 11 fixes. yfinance is stubbed so these run offline."""
import importlib.util
import io
import json
import os
import subprocess
import sys
import types
import urllib.error
from datetime import datetime
from unittest import mock

import numpy as np
import pandas as pd
import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ET = __import__("zoneinfo").ZoneInfo("America/New_York")


def _load(name):
    sys.modules.setdefault("yfinance", types.ModuleType("yfinance"))
    spec = importlib.util.spec_from_file_location(f"taz_{name}", os.path.join(HERE, f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


scanner = _load("scanner")
discord_post = _load("discord_post")


class FakeNow(datetime):
    fixed = None

    @classmethod
    def now(cls, tz=None):
        return cls.fixed


def _daily(last_day, n=5):
    idx = pd.date_range(end=last_day, periods=n, freq="D")  # tz-naive, like yf.download
    return pd.DataFrame({"Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.5, "Volume": 100}, index=idx)


def _at(y, m, d, hh, mm):
    return FakeNow(y, m, d, hh, mm, tzinfo=ET)


def test_daily_forming_bar_dropped_midday():
    FakeNow.fixed = _at(2026, 12, 10, 11, 30)
    with mock.patch.object(scanner, "datetime", FakeNow):
        out = scanner.drop_forming_bar(_daily("2026-12-10"), "daily")
    assert str(out.index[-1].date()) == "2026-12-09"


def test_daily_bar_kept_after_close():
    FakeNow.fixed = _at(2026, 12, 10, 16, 30)
    with mock.patch.object(scanner, "datetime", FakeNow):
        out = scanner.drop_forming_bar(_daily("2026-12-10"), "daily")
    assert str(out.index[-1].date()) == "2026-12-10"


def test_last_hourly_bar_kept_after_close():
    FakeNow.fixed = _at(2026, 12, 10, 16, 10)
    idx = pd.DatetimeIndex([pd.Timestamp("2026-12-10 14:30", tz=ET), pd.Timestamp("2026-12-10 15:30", tz=ET)])
    df = pd.DataFrame({"Close": [1, 2]}, index=idx)
    with mock.patch.object(scanner, "datetime", FakeNow):
        assert len(scanner.drop_forming_bar(df, "hourly")) == 2
    FakeNow.fixed = _at(2026, 12, 10, 15, 45)
    with mock.patch.object(scanner, "datetime", FakeNow):
        assert len(scanner.drop_forming_bar(df, "hourly")) == 1


def test_detect_survives_missing_volume():
    n = 70
    idx = pd.date_range(end="2026-12-09", periods=n, freq="D")
    close = np.linspace(100, 90, n)
    df = pd.DataFrame({"Open": close + 1, "High": close + 2, "Low": close - 1,
                       "Close": close, "Volume": [np.nan] * n}, index=idx)
    df.iloc[-1, df.columns.get_loc("Close")] = 80.0  # gap down through the SMAs
    df.iloc[-1, df.columns.get_loc("Low")] = 79.0
    df = scanner.add_indicators(df)
    sigs = scanner.detect(df, "TEST", "daily")  # used to raise on int(NaN)
    assert sigs and all(s["volume_avg20"] == 0 for s in sigs)


def test_single_symbol_batch_with_ticker_columns():
    idx = pd.date_range(end="2026-12-09", periods=3, freq="D")
    cols = pd.MultiIndex.from_product([["AAPL"], ["Open", "High", "Low", "Close", "Volume"]])
    raw = pd.DataFrame(1.0, index=idx, columns=cols)
    scanner.yf.download = lambda *a, **k: raw
    out = scanner.fetch_batch(["AAPL"], "1d", "1y")
    assert list(out["AAPL"].columns) == ["Open", "High", "Low", "Close", "Volume"]


def test_discord_retries_rate_limit_then_succeeds():
    calls = []

    class Resp:
        status = 204
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake_open(req, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError("u", 429, "rate", {}, io.BytesIO(b'{"retry_after": 1.5}'))
        return Resp()

    waits = []
    with mock.patch.object(discord_post.urllib.request, "urlopen", fake_open):
        discord_post._send(object(), sleep=waits.append)
    assert len(calls) == 2 and waits == [1.5]


def test_discord_gives_up_on_bad_webhook():
    def fake_open(req, timeout):
        raise urllib.error.HTTPError("u", 404, "gone", {}, io.BytesIO(b""))
    with mock.patch.object(discord_post.urllib.request, "urlopen", fake_open):
        with pytest.raises(RuntimeError):
            discord_post._send(object(), sleep=lambda s: None)


def _run_orchestrator(tmp_path, post_rc, dry_run=False):
    """Run taz_run.py from a copy whose scanner/poster are tiny fakes."""
    src = open(os.path.join(HERE, "taz_run.py")).read()
    (tmp_path / "taz_run.py").write_text(src)
    (tmp_path / "scanner.py").write_text(
        'import json;print(json.dumps([{"ticker":"AAPL","timeframe":"daily","signal":"x","bar_time":"t"}]))')
    (tmp_path / "discord_post.py").write_text(f"import sys;sys.stdin.read();sys.exit({post_rc})")
    args = [sys.executable, str(tmp_path / "taz_run.py"), "--timeframe", "daily", "--webhook-id", "1"]
    if dry_run:
        args.append("--dry-run")
    p = subprocess.run(args, capture_output=True, text=True)
    seen = tmp_path / ".state" / "seen.json"
    return p.returncode, (json.loads(seen.read_text()) if seen.exists() else {})


def test_failed_post_keeps_items_unseen(tmp_path):
    rc, seen = _run_orchestrator(tmp_path, post_rc=1)
    assert rc == 1 and not seen.get("signals")


def test_dry_run_does_not_mark_items_seen(tmp_path):
    rc, seen = _run_orchestrator(tmp_path, post_rc=0, dry_run=True)
    assert rc == 0 and not seen.get("signals")


def test_successful_post_marks_items_seen(tmp_path):
    rc, seen = _run_orchestrator(tmp_path, post_rc=0)
    assert rc == 0 and len(seen["signals"]) == 1
