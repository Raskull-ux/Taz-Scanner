#!/usr/bin/env python3
"""Replay the daily scanner over past candles and score what happened next.

For every past trading day it runs scanner.detect() on the data up to that day
only (no lookahead), the same way a 4:15 PM run would have seen it, then
measures the close-to-close move 1, 3 and 5 days later. Bearish signals count
as right when the price fell, bullish ones when it rose. Volume spikes are
neutral and get no hit rate.

    python replay_scanner.py --limit 20                 # first 20 tickers, 2 years (yfinance)
    python replay_scanner.py --csv bars.csv             # your own daily bars, no network
    python replay_scanner.py --out replay_summary.md    # also save the table

CSV columns: Date, Open, High, Low, Close, Volume, and Ticker when it holds more
than one symbol. This measures the stock move only, not an options trade.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import types

_HERE = os.path.dirname(os.path.abspath(__file__))
# Same reason as scanner.py: this repo's calendar.py hides the stdlib module.
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.modules.pop("calendar", None)

import pandas as pd  # noqa: E402

try:  # yfinance is only needed to download; a CSV replay works without it
    import yfinance  # noqa: F401,E402
    HAVE_YF = True
except ImportError:
    sys.modules["yfinance"] = types.ModuleType("yfinance")
    HAVE_YF = False

_spec = importlib.util.spec_from_file_location("taz_scanner_core", os.path.join(_HERE, "scanner.py"))
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)

HORIZONS = (1, 3, 5)
WARMUP = 61  # detect() needs this many bars


def replay_symbol(df: pd.DataFrame, symbol: str) -> list[dict]:
    """Every daily signal the scanner would have fired, with the moves that followed."""
    df = df.sort_index()
    ind = S.add_indicators(df)   # rolling means only look back, so computing once is safe
    closes = df["Close"].astype(float).tolist()
    rows = []
    for i in range(WARMUP - 1, len(ind)):
        for sig in S.detect(ind.iloc[: i + 1], symbol, "daily"):
            row = {"ticker": symbol, "date": str(ind.index[i])[:10], "signal": sig["signal"],
                   "direction": sig["direction"], "close": closes[i]}
            for h in HORIZONS:
                row[f"ret_{h}d"] = (closes[i + h] / closes[i] - 1) if i + h < len(closes) else None
            rows.append(row)
    return rows


def summarize(rows: list[dict]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame()
    t = pd.DataFrame(rows)
    sign = t["direction"].map({"bearish": -1, "bullish": 1}).fillna(0)
    out = []
    for name, g in t.groupby("signal"):
        s = sign[g.index]
        rec = {"signal": name, "direction": g["direction"].iloc[0], "count": len(g)}
        for h in HORIZONS:
            r = g[f"ret_{h}d"].astype(float)
            done = r.notna()
            if s.iloc[0] == 0 or not done.any():
                rec[f"right_{h}d"] = None
                rec[f"avg_move_{h}d"] = round(100 * r[done].mean(), 2) if done.any() else None
            else:
                directional = r[done] * s[done]
                rec[f"right_{h}d"] = round(100 * (directional > 0).mean(), 1)
                rec[f"avg_move_{h}d"] = round(100 * directional.mean(), 2)
        out.append(rec)
    return pd.DataFrame(out).sort_values("count", ascending=False).reset_index(drop=True)


def md_table(t: pd.DataFrame) -> str:
    if t.empty:
        return "No signals in this period.\n"
    cols = list(t.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, r in t.astype(object).iterrows():
        lines.append("| " + " | ".join("" if pd.isna(v) else str(v) for v in r) + " |")
    return "\n".join(lines) + "\n"


def load_csv(path: str) -> dict[str, pd.DataFrame]:
    raw = pd.read_csv(path)
    raw["Date"] = pd.to_datetime(raw["Date"]).dt.tz_localize(None)
    cols = ["Open", "High", "Low", "Close", "Volume"]
    if "Ticker" in raw.columns:
        return {t: g.set_index("Date")[cols] for t, g in raw.groupby("Ticker")}
    return {os.path.splitext(os.path.basename(path))[0].upper(): raw.set_index("Date")[cols]}


def main() -> int:
    ap = argparse.ArgumentParser(description="replay the daily scanner on past candles")
    ap.add_argument("--csv", help="daily bars CSV instead of downloading")
    ap.add_argument("--tickers", default=os.path.join(_HERE, "tickers.json"))
    ap.add_argument("--limit", type=int, default=0, help="first N tickers only")
    ap.add_argument("--period", default="2y", help="yfinance history length")
    ap.add_argument("--out", help="save the summary table (markdown) here")
    ap.add_argument("--trades", help="save every signal and its moves (CSV) here")
    args = ap.parse_args()

    if args.csv:
        frames = load_csv(args.csv)
    else:
        if not HAVE_YF:
            print("yfinance is not installed; pass --csv or install requirements.txt", file=sys.stderr)
            return 2
        with open(args.tickers) as f:
            symbols = [e["ticker"] for e in json.load(f)]
        if args.limit:
            symbols = symbols[: args.limit]
        frames = {}
        for i in range(0, len(symbols), 60):
            frames.update(S.fetch_batch(symbols[i:i + 60], "1d", args.period))
        frames = {k: S.drop_forming_bar(v, "daily") for k, v in frames.items()}

    rows = []
    for sym, df in frames.items():
        rows.extend(replay_symbol(df, sym))
    table = summarize(rows)
    text = (f"Daily scanner replay: {len(frames)} tickers, {len(rows)} signals. "
            f"right = moved the signal's way; avg_move = % move in the signal's direction.\n\n"
            + md_table(table))
    print(text)
    if args.out:
        with open(args.out, "w") as f:
            f.write(text)
    if args.trades:
        pd.DataFrame(rows).to_csv(args.trades, index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
