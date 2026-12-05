"""B. Forecast and backtest: Timestral, 6 h horizon, last 7 days held out, baseline = persistence,
every forecast stored in ClickHouse.

Usage: python -m soc.backtest [--horizon 6] [--held-out-days 7] [--threshold 100] [--every 1] [--model ...]
       python -m soc.backtest --live-only   # only the live forecast (ssh_risk); no backtest, ssh_backtests untouched

Backtest: for every origin hour in the held-out period, each network is forecast from its history up to that
hour only (the model never sees what comes after), then compared with what really happened and with persistence
(the last observed hour repeated). Then a live forecast from the last hour of the log, for the agents.

An "at-risk window" is (network, origin) where the campaign is already running (attempts in the 6 h before the
origin) and the next 6 h total at least `threshold` failed attempts. Two alert levels from the same forecast:
"act" when the median total reaches the threshold (few false alarms), "watch" when only the q90 total does (catches
more, noisier). Persistence flags it when 6 x the last hour does. We forecast the escalation of a campaign that has
started; we do not claim to predict when an attack begins.

Tables:
  ssh_forecasts   one row per (run, network, origin, step): q10 / median / q90, persistence, actual
  ssh_backtests   one row per run: the metrics below
  ssh_risk        view, the latest live forecast per network with its level (act / watch / ok): what the agents read
"""
import argparse
import datetime as dt
import uuid

import numpy as np
import pandas as pd

from hack import data
from hack.forecast import model as load_model

DDL = [
    """CREATE TABLE IF NOT EXISTS ssh_forecasts (
        run_id String, kind LowCardinality(String), model LowCardinality(String), network LowCardinality(String),
        origin DateTime, ts DateTime, step UInt8, q10 Float32, median Float32, q90 Float32,
        persistence Float32, actual Nullable(Float32), created DateTime DEFAULT now()
    ) ENGINE = MergeTree ORDER BY (run_id, network, origin, step)""",
    """CREATE TABLE IF NOT EXISTS ssh_backtests (
        run_id String, created DateTime, model String, horizon UInt8, held_out_hours UInt16, origins UInt16,
        networks UInt16, threshold Float32, mae Float32, mae_persistence Float32, gain Float32, coverage_80 Float32,
        at_risk UInt32, caught_median UInt32, false_alarms_median UInt32, caught_q90 UInt32, false_alarms_q90 UInt32,
        caught_persistence UInt32, false_alarms_persistence UInt32
    ) ENGINE = MergeTree ORDER BY created""",
    """CREATE OR REPLACE VIEW ssh_risk AS
    WITH (SELECT argMax(run_id, created) FROM ssh_forecasts WHERE kind = 'live') AS live_run,
         (SELECT argMax(threshold, created) FROM ssh_backtests) AS thr
    SELECT f.network AS network, any(f.origin) AS origin,
           multiIf(sum(f.median) >= thr, 'act', sum(f.q90) >= thr, 'watch', 'ok') AS level, thr AS threshold,
           sum(f.median) AS next_6h_median, sum(f.q90) AS next_6h_q90, sum(f.q10) AS next_6h_q10,
           any(h.last_6h) AS last_6h, any(n.ips) AS ips, any(n.invalid_users) AS invalid_users,
           any(n.accepted) AS accepted_logins, live_run AS run_id
    FROM ssh_forecasts AS f
    LEFT JOIN (SELECT network, sum(failed) AS last_6h FROM ssh_hourly
               WHERE ts > (SELECT max(ts) FROM ssh_hourly) - INTERVAL 6 HOUR GROUP BY network) AS h
        ON h.network = f.network
    LEFT JOIN ssh_networks AS n ON n.network = f.network
    WHERE f.run_id = live_run
    GROUP BY f.network ORDER BY next_6h_q90 DESC""",
]


def load_matrix(c):
    """Hourly failed attempts, one column per network, every hour present."""
    df = c.query_df("SELECT network, ts, failed FROM ssh_hourly ORDER BY ts")
    m = df.pivot(index="ts", columns="network", values="failed").astype("float32").fillna(0)
    m.index = pd.DatetimeIndex(m.index).as_unit("ns")
    return m.asfreq("h", fill_value=0)


def predict(model, m, end, horizon):
    """Forecast `horizon` hours after row `end` (exclusive) for every column at once: arrays (networks, horizon)."""
    ctx = m.iloc[:end].to_numpy().T  # (B, T)
    fc = model.forecast(ctx, prediction_length=horizon)
    q = lambda a: np.asarray(a, dtype="float32").reshape(ctx.shape[0], -1)[:, :horizon]
    return q(fc.quantile(0.1)), q(fc.median), q(fc.quantile(0.9))


def utc(ts):
    """ClickHouse stores UTC; a naive datetime would be read as local time by the driver and shifted."""
    return ts.to_pydatetime().replace(tzinfo=dt.timezone.utc)


def rows(run_id, kind, model_name, m, end, horizon, q10, med, q90):
    nets, origin = list(m.columns), m.index[end - 1]
    last = m.iloc[end - 1].to_numpy()
    out = []
    for i, net in enumerate(nets):
        for k in range(horizon):
            r = end + k
            actual = float(m.iat[r, i]) if r < len(m) else None
            out.append([run_id, kind, model_name, net, utc(origin), utc(origin + pd.Timedelta(hours=k + 1)),
                        k + 1, float(q10[i, k]), float(med[i, k]), float(q90[i, k]), float(last[i]), actual])
    return out


COLS = ["run_id", "kind", "model", "network", "origin", "ts", "step", "q10", "median", "q90", "persistence", "actual"]


def run(horizon=6, held_out_days=7, threshold=100.0, every=1, model_name=None, c=None, live_only=False):
    c = c or data.client()
    for sql in DDL:
        c.command(sql)
    if not live_only and c.query("SELECT count() FROM ssh_raw WHERE line_no >= 100000000").result_rows[0][0]:
        # the reference metrics are computed on the real log only (see soc.simulate)
        raise SystemExit("simulated lines are loaded: run `python -m soc.simulate --reset` first, or use --live-only")
    model = load_model(model_name)
    model_name = model_name or "mistralai/Timestral-28M"
    m = load_matrix(c)
    if live_only:
        live_id = f"live-{dt.datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
        q10, med, q90 = predict(model, m, len(m), horizon)
        c.insert("ssh_forecasts", rows(live_id, "live", model_name, m, len(m), horizon, q10, med, q90), column_names=COLS)
        return dict(run_id=live_id, model=model_name, networks=m.shape[1], origin=m.index[-1], horizon=horizon)
    held = held_out_days * 24
    first, last = len(m) - held, len(m) - horizon  # origins whose whole horizon is known
    origins = list(range(first, last + 1, every))
    run_id = f"bt-{dt.datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"

    err, err_p, inside, n = 0.0, 0.0, 0, 0
    at_risk = caught_m = caught_q = caught_p = fa_m = fa_q = fa_p = 0
    for end in origins:
        q10, med, q90 = predict(model, m, end, horizon)
        actual = m.iloc[end:end + horizon].to_numpy().T  # (B, horizon)
        pers = np.repeat(m.iloc[end - 1].to_numpy()[:, None], horizon, axis=1)
        err += np.abs(med - actual).sum()
        err_p += np.abs(pers - actual).sum()
        inside += ((actual >= q10) & (actual <= q90)).sum()
        n += actual.size
        running = m.iloc[max(0, end - 6):end].to_numpy().sum(axis=0) > 0
        risky = running & (actual.sum(axis=1) >= threshold)
        flag_m = running & (med.sum(axis=1) >= threshold)
        flag_q = running & (q90.sum(axis=1) >= threshold)
        flag_p = running & (pers.sum(axis=1) >= threshold)
        at_risk += risky.sum()
        caught_m += (risky & flag_m).sum()
        caught_q += (risky & flag_q).sum()
        caught_p += (risky & flag_p).sum()
        fa_m += (~risky & flag_m).sum()
        fa_q += (~risky & flag_q).sum()
        fa_p += (~risky & flag_p).sum()
        c.insert("ssh_forecasts", rows(run_id, "backtest", model_name, m, end, horizon, q10, med, q90), column_names=COLS)

    metrics = dict(
        run_id=run_id, created=dt.datetime.now(dt.timezone.utc).replace(microsecond=0), model=model_name, horizon=horizon,
        held_out_hours=held, origins=len(origins), networks=m.shape[1], threshold=threshold,
        mae=err / n, mae_persistence=err_p / n, gain=1 - err / err_p if err_p else 0.0, coverage_80=inside / n,
        at_risk=int(at_risk), caught_median=int(caught_m), false_alarms_median=int(fa_m),
        caught_q90=int(caught_q), false_alarms_q90=int(fa_q),
        caught_persistence=int(caught_p), false_alarms_persistence=int(fa_p))
    c.insert("ssh_backtests", [list(metrics.values())], column_names=list(metrics))

    # live forecast: from the last hour of the log, for the agents (ssh_risk)
    live_id = run_id.replace("bt-", "live-")
    q10, med, q90 = predict(model, m, len(m), horizon)
    c.insert("ssh_forecasts", rows(live_id, "live", model_name, m, len(m), horizon, q10, med, q90), column_names=COLS)
    return metrics


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--horizon", type=int, default=6)
    ap.add_argument("--held-out-days", type=int, default=7)
    ap.add_argument("--threshold", type=float, default=100.0, help="failed attempts in the next horizon = at risk")
    ap.add_argument("--every", type=int, default=1, help="hours between two backtest origins")
    ap.add_argument("--model", default=None, help="default: TIMESTRAL_MODEL or mistralai/Timestral-28M")
    ap.add_argument("--live-only", action="store_true", help="only the live forecast from the last hour (no backtest)")
    a = ap.parse_args()
    r = run(a.horizon, a.held_out_days, a.threshold, a.every, a.model, live_only=a.live_only)
    if a.live_only:
        print(f"live run {r['run_id']} | {r['model']} | {r['networks']} networks from {r['origin']}, {r['horizon']} h ahead")
        return
    print(f"run {r['run_id']} | {r['model']} | {r['networks']} networks x {r['origins']} origins, {r['horizon']} h ahead")
    print(f"MAE {r['mae']:.2f} vs persistence {r['mae_persistence']:.2f} (gain {r['gain']:+.0%}) | "
          f"q10-q90 coverage {r['coverage_80']:.0%}")
    print(f"at-risk windows (>= {r['threshold']:.0f} attempts in {r['horizon']} h, campaign running): {r['at_risk']}")
    for label, k in (("Timestral median (act) ", "median"), ("Timestral q90 (watch)  ", "q90"),
                     ("persistence (baseline)", "persistence")):
        print(f"  {label}: caught {r['caught_' + k]:4} | false alarms {r['false_alarms_' + k]:4}")


if __name__ == "__main__":
    main()
