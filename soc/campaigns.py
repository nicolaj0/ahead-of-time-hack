"""Backtest results counted per campaign instead of per 6 h window (read-only).

Usage: python -m soc.campaigns [--run <run_id>]   (default: the latest backtest run)

The backtest scores every hourly origin, so one long campaign yields many overlapping at-risk windows. Here
consecutive at-risk origins of the same network are merged into one escalation episode, and consecutive
flagged-but-not-at-risk origins into one false-alarm episode. For each rule:
  caught            episodes flagged at least once
  caught on time    episodes flagged at their first at-risk hour (the warning came before the next 6 h played out)
  false alarms      false-alarm episodes (an on-call would be paged once per episode, not once per hour)
Nothing is written to ClickHouse.
"""
import argparse

import numpy as np
import pandas as pd

from hack import data


def episodes(mask):
    """Number of runs of True in a boolean array, and the start index of each run."""
    m = np.asarray(mask, dtype=bool)
    starts = np.flatnonzero(m & ~np.r_[False, m[:-1]])
    ends = np.flatnonzero(m & ~np.r_[m[1:], False])
    return list(zip(starts, ends))


def run(run_id=None, c=None):
    c = c or data.client()
    bt = c.query_df("SELECT * FROM ssh_backtests ORDER BY created DESC")
    row = bt.iloc[0] if run_id is None else bt[bt.run_id == run_id].iloc[0]
    run_id, thr = row.run_id, float(row.threshold)
    f = c.query_df("""SELECT network, origin, sum(median) AS med, sum(q90) AS q90, any(persistence) * count() AS pers,
                             sum(actual) AS actual
                      FROM ssh_forecasts WHERE run_id = %(r)s GROUP BY network, origin ORDER BY network, origin""",
                   parameters={"r": run_id})
    h = c.query_df("SELECT network, ts, failed FROM ssh_hourly ORDER BY network, ts")
    h["prev6"] = h.groupby("network")["failed"].transform(lambda s: s.rolling(6, min_periods=1).sum())
    f = f.merge(h[["network", "ts", "prev6"]], left_on=["network", "origin"], right_on=["network", "ts"], how="left")
    f["running"] = f["prev6"].fillna(0) > 0
    f["risky"] = f["running"] & (f["actual"] >= thr)

    rules = {"median (act)": "med", "q90 (watch)": "q90", "persistence": "pers"}
    out = {r: dict(caught=0, on_time=0, false_alarms=0) for r in rules}
    total = 0
    for _, g in f.groupby("network"):
        g = g.sort_values("origin")
        risky = g["risky"].to_numpy()
        eps = episodes(risky)
        total += len(eps)
        for r, col in rules.items():
            flag = (g["running"] & (g[col] >= thr)).to_numpy()
            for s, e in eps:
                out[r]["caught"] += bool(flag[s:e + 1].any())
                out[r]["on_time"] += bool(flag[s])
            out[r]["false_alarms"] += len(episodes(flag & ~risky))
    return run_id, thr, total, int(f["risky"].sum()), out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default=None)
    a = ap.parse_args()
    run_id, thr, total, windows, out = run(a.run)
    print(f"run {run_id} | threshold {thr:.0f} | {windows} at-risk windows = {total} escalation episodes")
    for r, v in out.items():
        print(f"  {r:14}: caught {v['caught']:3}/{total} | on time {v['on_time']:3}/{total} | "
              f"false-alarm episodes {v['false_alarms']:3}")


if __name__ == "__main__":
    main()
