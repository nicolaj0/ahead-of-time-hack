"""At-risk labels for every held-out week, same definition as team-repo soc/backtest.py and soc/campaigns.py.

Usage: python scripts/build_labels.py data/ssh/SSH_combined.log deliverable/labels_at_risk.csv [--top 300]
One row per at-risk (network, origin): the campaign is running (attempts in the 6 h before the origin) and the
next 6 h total >= 100 failed attempts. Consecutive at-risk origins of one network = one campaign (episode).
"""
import argparse

import numpy as np
import pandas as pd

from eval_enrichment import HELD, HORIZON, ROOT, THRESHOLD, episodes, hourly

ap = argparse.ArgumentParser()
ap.add_argument("log")
ap.add_argument("out")
ap.add_argument("--top", type=int, default=300)
a = ap.parse_args()
nets, hours, mats = hourly(a.log, a.top)
y = mats["failed"]
T = y.shape[1]
source = pd.read_csv(ROOT / "data/ssh/networks_map.csv").set_index("network")["source"]
rows = []
for week in range(4):
    first, last = max(HORIZON, T - HELD * (week + 1)), T - HORIZON - HELD * week
    ends = np.arange(first, last + 1)
    for i, net in enumerate(nets):
        risky = np.array([(y[i, e - 6:e].sum() > 0) and (y[i, e:e + HORIZON].sum() >= THRESHOLD) for e in ends])
        for k, (s, e) in enumerate(episodes(risky)):
            for j in range(s, e + 1):
                end = ends[j]
                rows.append([f"{net}.0/24", source.get(f"{net}.0/24", "real"), week, f"w{week}-{net}-{k}",
                             hours[end - 1], int(y[i, end - 6:end].sum()), int(y[i, end:end + HORIZON].sum())])
df = pd.DataFrame(rows, columns=["network", "source", "held_out_week", "campaign_id", "origin",
                                 "failed_last_6h", "failed_next_6h"])
df["origin"] = pd.to_datetime(df.origin).dt.strftime("%Y-%m-%d %H:%M:%S")
df.to_csv(a.out, index=False)
print(df.groupby(["held_out_week", "source"]).agg(windows=("origin", "size"), campaigns=("campaign_id", "nunique")))
