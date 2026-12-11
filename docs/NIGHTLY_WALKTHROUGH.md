# Walkthrough: what this scanner does each day and how to read its alerts

Plain-language guide. Times are New York time. It describes the scanner as
it runs once branch `fix/overnight-review-2026-12-11` (PR #1) is merged.
Research alerts only. It places no orders.

## What runs each trading day

There is no GitHub schedule. The scanner runs on the outside scheduler it
was set up with, which starts `taz_run.py`. Suggested weekday rhythm:

| When | Job | What it posts |
|---|---|---|
| Every 30 min, 9:30 AM to 4 PM | Hourly scan plus market news | New signals and headlines only, as red Discord cards with chart links |
| 10 AM, noon, 2 PM, 4 PM | 4-hour scan | New signals only |
| 4:15 PM | Daily scan plus earnings calendar | New signals and tomorrow's earnings for watched names |
| Evening | `python health.py` | Nothing. It exits with a problem when the runs are not happening. |

It watches about 200 large stocks for bearish SMA 10, 20 and 50 tests and
crosses, gravestone dojis, weak closes and volume spikes. It never posts the
same item twice, and an item only counts as sent once Discord accepts it.

## How to read a scanner card

Each red card names the ticker, timeframe and signal, with price, volume
against its 20-bar average, and a chart link. A volume spike alone is
neutral, not a sell signal.

## What the health check means

Every real run writes `.state/last_run.json`. `health.py` reads it.

| What you see | What it means | What to do |
|---|---|---|
| "all good" | Runs are happening and the last one had no problems | Nothing |
| A problem line | A feed crashed or timed out, a credential was missing, the data source returned too little, or a Discord post failed | The line names which. A missing credential means reconnecting it where the scanner runs. |

The daily run counts as late 3 hours after 4:15 PM on weekdays. During 10:30
AM to 4:30 PM, a gap over 90 minutes between hourly runs counts as a problem.

If fewer than half the tickers return data, the scan stops with exit code 2
instead of posting zero signals as if the market were quiet.

## Replaying past days

`python replay_scanner.py --help`. It finds past signals with no peeking
ahead and shows 1, 3 and 5 day returns after each. `--csv` saves a table.

## After merging PR #1

1. The scheduler's copy of the code has to pull the new code.
2. Then `python taz_run.py --timeframe daily --dry-run` should print cards and post nothing.
3. After the next real daily run, `python health.py` should say "all good".
4. If news or the calendar is not set up where it runs, every run now reports that as a problem. That is new and on purpose.

## Known limits

- The health check does not know market holidays, so a holiday can raise a false alarm.
