"""Local replay of team-repo soc/backtest.py (no ClickHouse) to measure which data enrichment cuts false alarms.

Usage: python scripts/eval_enrichment.py LOG [--top 150] [--variants base,ips,calendar,dshield,all] [--model ...]
Same rules as soc/backtest.py: 6 h horizon, last 7 days held out, threshold 100, alert "act" = median total >= threshold.
"""
import argparse
import pathlib
import re

import numpy as np
import pandas as pd
from timestral import TimestralForecaster

ROOT = pathlib.Path(__file__).resolve().parents[1]
IP = re.compile(r"(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})")
MSG = re.compile(r"sshd\[\d+\]: (.*)$")
REP = re.compile(r"repeated (\d+) times")
HORIZON, HELD, THRESHOLD = 6, 7 * 24, 100


def hourly(path, top):
    rows = []
    for line in open(path, errors="replace"):
        m = MSG.search(line)
        ip = m and IP.search(m.group(1))
        if not ip:
            continue
        msg = m.group(1)
        rep = msg.startswith("message repeated")
        failed = msg.startswith("Failed ") or (rep and "Failed" in msg)
        n = int(REP.search(msg).group(1)) if rep else 1
        stamp = line[:15]
        rows.append((("2017 " if stamp.startswith("Dec") else "2018 ") + stamp, ".".join(ip.groups()[:3]),
                     ip.group(0), n if failed else 0, int(msg.startswith("Invalid user "))))
    df = pd.DataFrame(rows, columns=["ts", "network", "ip", "failed", "invalid"])
    df["ts"] = pd.to_datetime(df.ts, format="%Y %b %d %H:%M:%S").dt.floor("h")
    f = df[df.failed > 0]
    stats = f.groupby("network").agg(failed=("failed", "sum"), hours=("ts", "nunique"))
    nets = stats[stats.hours >= 3].sort_values("failed", ascending=False).head(top).index
    hours = pd.date_range(df.ts.min(), df.ts.max(), freq="h")
    g = df[df.network.isin(nets)].groupby(["ts", "network"]).agg(
        failed=("failed", "sum"), invalid=("invalid", "sum"), ips=("ip", "nunique"))
    mats = {k: g[k].unstack().reindex(index=hours, columns=nets).fillna(0).to_numpy("float32").T for k in g}
    return list(nets), hours, mats  # each (B, T)


def calendar(hours, horizon):
    idx = hours.append(pd.date_range(hours[-1], periods=horizon + 1, freq="h")[1:])
    h = idx.hour.to_numpy()
    md = idx.strftime("%m-%d")
    holiday = np.isin(md, ["12-24", "12-25", "12-26", "12-31", "01-01"]).astype("float32")
    return np.stack([np.sin(2 * np.pi * h / 24), np.cos(2 * np.pi * h / 24), holiday]).astype("float32")  # (3, T+H)


def dshield(hours):
    d = pd.read_csv(ROOT / "data/dshield/dshield_ports_daily.csv")
    d = d[d.port == 22].set_index("date")["records"]
    # The team maps December to 2017 and January to 2018; the log really is Dec 2016 - Jan 2017.
    real = [f"{t.year - 1}-{t:%m-%d}" for t in hours]
    return np.log1p(d.reindex(real).ffill().to_numpy("float32"))[None, :]  # (1, T)


def episodes(mask):
    """Runs of True along the origin axis, as in team-repo soc/campaigns.py."""
    m = np.asarray(mask, dtype=bool)
    return list(zip(np.flatnonzero(m & ~np.r_[False, m[:-1]]), np.flatnonzero(m & ~np.r_[m[1:], False])))


def campaigns(risky, flag):
    """(B, origins) masks -> caught episodes, caught at their first at-risk hour, false-alarm episodes."""
    caught = on_time = fa = 0
    for r, f in zip(risky, flag):
        for s, e in episodes(r):
            caught += bool(f[s:e + 1].any())
            on_time += bool(f[s])
        fa += len(episodes(f & ~r))
    return caught, on_time, fa


def run(model, nets, hours, mats, variant, week=0):
    """week 0 = the team's held-out week (last 7 days); week k = the 7 days ending k weeks earlier."""
    y = mats["failed"]
    B, T = y.shape
    first, last = max(HORIZON, T - HELD * (week + 1)), T - HORIZON - HELD * week
    masks = {"risky": [], "act": [], "pers": []}
    cal = calendar(hours, HORIZON) if variant in ("calendar", "all") else None
    ds = dshield(hours) if variant in ("dshield", "all") else None
    res = dict(at_risk=0, caught=0, fa=0, caught_p=0, fa_p=0, err=0.0, err_p=0.0, n=0)
    for end in range(first, last + 1):
        kw = {}
        past = []
        if variant in ("ips", "all"):
            past += [np.log1p(mats["ips"][:, None, :end]), np.log1p(mats["invalid"][:, None, :end])]
        if ds is not None:
            past.append(np.broadcast_to(ds[None, :, :end], (B, 1, end)))
        if past:
            kw["past_covariates"] = np.concatenate(past, axis=1)
        if cal is not None:
            kw["known_covariates"] = np.broadcast_to(cal[None, :, :end + HORIZON], (B, cal.shape[0], end + HORIZON)).copy()
        ctx = y[:, :end] if not kw else y[:, None, :end]
        fc = model.forecast(ctx, prediction_length=HORIZON, **kw)
        med = np.asarray(fc.median, dtype="float32").reshape(B, -1)[:, :HORIZON]
        actual = y[:, end:end + HORIZON]
        pers = np.repeat(y[:, end - 1:end], HORIZON, axis=1)
        running = y[:, max(0, end - 6):end].sum(1) > 0
        risky = running & (actual.sum(1) >= THRESHOLD)
        flag = running & (med.sum(1) >= THRESHOLD)
        flag_p = running & (pers.sum(1) >= THRESHOLD)
        masks["risky"].append(risky); masks["act"].append(flag); masks["pers"].append(flag_p)
        res["at_risk"] += risky.sum()
        res["caught"] += (risky & flag).sum()
        res["fa"] += (~risky & flag).sum()
        res["caught_p"] += (risky & flag_p).sum()
        res["fa_p"] += (~risky & flag_p).sum()
        res["err"] += np.abs(med - actual).sum()
        res["err_p"] += np.abs(pers - actual).sum()
        res["n"] += actual.size
    risky_m = np.stack(masks["risky"], 1)
    res["episodes"] = sum(len(episodes(r)) for r in risky_m)
    res["ep_act"] = campaigns(risky_m, np.stack(masks["act"], 1))
    res["ep_pers"] = campaigns(risky_m, np.stack(masks["pers"], 1))
    res["span"] = f"{hours[first - 1]:%m-%d %H}h..{hours[last - 1]:%m-%d %H}h"
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("log")
    ap.add_argument("--top", type=int, default=150)
    ap.add_argument("--variants", default="base,ips,calendar,dshield,all")
    ap.add_argument("--model", default="mistralai/Timestral-28M")
    ap.add_argument("--weeks", default="0", help="held-out weeks, 0 = the team's last week, e.g. 0,1,2,3")
    a = ap.parse_args()
    nets, hours, mats = hourly(a.log, a.top)
    model = TimestralForecaster.from_pretrained(a.model)
    print(f"{a.log} | {len(nets)} networks | {a.model}", flush=True)
    for w in map(int, a.weeks.split(",")):
      for v in a.variants.split(","):
        r = run(model, nets, hours, mats, v, w)
        (c, o, f), (cp, op, fp) = r["ep_act"], r["ep_pers"]
        print(f"week -{w} {r['span']} | {v:9} campaigns {r['episodes']:3} | Timestral caught {c:3} on time {o:3} "
              f"FA episodes {f:3} | persistence caught {cp:3} on time {op:3} FA episodes {fp:3}", flush=True)
        print(f"{v:9} at-risk {r['at_risk']:4} | Timestral caught {r['caught']:4} FA {r['fa']:4} | "
              f"persistence caught {r['caught_p']:4} FA {r['fa_p']:4} | MAE {r['err'] / r['n']:.2f} "
              f"vs {r['err_p'] / r['n']:.2f}", flush=True)


if __name__ == "__main__":
    main()
