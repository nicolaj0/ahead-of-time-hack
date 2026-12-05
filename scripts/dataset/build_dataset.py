"""One big hourly CSV: every (network, hour), the team's ssh_hourly columns + enrichments + at-risk labels.

Usage: cd scripts && python build_dataset.py ../data/ssh/SSH_combined.log ../deliverable/ssh_dataset_hourly.csv [--top 300]
"""
import argparse
import re

import numpy as np
import pandas as pd

from eval_enrichment import HELD, HORIZON, ROOT, THRESHOLD, episodes, hourly

ap = argparse.ArgumentParser()
ap.add_argument("log")
ap.add_argument("out")
ap.add_argument("--top", type=int, default=300)
a = ap.parse_args()
nets, hours, mats = hourly(a.log, a.top)
B, T = mats["failed"].shape

acc = re.compile(r"sshd\[\d+\]: Accepted \S+ for \S+ from (\d+\.\d+\.\d+)\.\d+")
hits = [(("2017 " if l.startswith("Dec") else "2018 ") + l[:15], m.group(1))
        for l in open(a.log, errors="replace") if (m := acc.search(l))]
accepted = pd.DataFrame(hits, columns=["ts", "network"])
accepted["ts"] = pd.to_datetime(accepted.ts, format="%Y %b %d %H:%M:%S").dt.floor("h")
accepted = accepted.groupby(["network", "ts"]).size()

y = mats["failed"]
week = np.full((B, T), -1)
at_risk = np.zeros((B, T), dtype=int)
campaign = np.full((B, T), "", dtype=object)
for w in range(4):
    first, last = max(HORIZON, T - HELD * (w + 1)), T - HORIZON - HELD * w
    ends = np.arange(first, last + 1)
    week[:, ends - 1] = w
    for i, net in enumerate(nets):
        r = np.array([(y[i, e - 6:e].sum() > 0) and (y[i, e:e + HORIZON].sum() >= THRESHOLD) for e in ends])
        for k, (s, e) in enumerate(episodes(r)):
            at_risk[i, ends[s:e + 1] - 1] = 1
            campaign[i, ends[s:e + 1] - 1] = f"w{w}-{net}-{k}"

ds = pd.read_csv(ROOT / "data/dshield/dshield_ports_daily.csv")
ds = ds[ds.port == 22].set_index("date")
real_day = [f"{t.year - 1}-{t:%m-%d}" for t in hours]  # the log is really Dec 2016 - Jan 2017
source = pd.read_csv(ROOT / "data/ssh/networks_map.csv").set_index("network")["source"]
holidays = {"12-24", "12-25", "12-26", "12-31", "01-01"}

df = pd.DataFrame({
    "network": np.repeat([f"{n}.0/24" for n in nets], T),
    "ts": np.tile(hours.strftime("%Y-%m-%d %H:%M:%S"), B),
    "failed": y.ravel().astype(int),
    "invalid_users": mats["invalid"].ravel().astype(int),
    "ips": mats["ips"].ravel().astype(int),
})
df["source"] = df.network.map(source).fillna("real")
df["server"] = np.where(df.source == "real", "LabSZ", "LabSZ2")
df["accepted"] = [accepted.get((n[:-5], t), 0) for n, t in zip(df.network, np.tile(hours, B))]
df["hour_of_day"] = np.tile(hours.hour, B)
df["day_of_week"] = np.tile(pd.to_datetime(real_day).dayofweek, B)  # real date, not the ingest year
df["is_holiday"] = np.tile([int(f"{t:%m-%d}" in holidays) for t in hours], B)
df["dshield_port22_records"] = np.tile(ds["records"].reindex(real_day).ffill().to_numpy(), B).astype("int64")
df["dshield_port22_sources"] = np.tile(ds["sources"].reindex(real_day).ffill().to_numpy(), B).astype("int64")
df["failed_next_6h"] = np.concatenate([[y[i, e:e + HORIZON].sum() if e + HORIZON <= T else -1
                                        for e in range(1, T + 1)] for i in range(B)]).astype(int)
df["held_out_week"] = week.ravel()
df["at_risk"] = at_risk.ravel()
df["campaign_id"] = campaign.ravel()
cols = ["network", "source", "server", "ts", "failed", "invalid_users", "accepted", "ips", "hour_of_day",
        "day_of_week", "is_holiday", "dshield_port22_records", "dshield_port22_sources", "failed_next_6h",
        "held_out_week", "at_risk", "campaign_id"]
df[cols].to_csv(a.out, index=False)
print(f"{len(df)} rows, {df.network.nunique()} networks, {T} hours -> {a.out}")
print(df[df.at_risk == 1].groupby(["held_out_week", "source"]).agg(windows=("ts", "size"), campaigns=("campaign_id", "nunique")).to_string())
