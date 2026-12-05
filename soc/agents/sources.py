"""Where the agents get their data. Both sources answer the same five questions, each with a bounded read:
ticks(), candidates(t), signals(t, min_failed), facts(net, t), history(net, t).
The on-call screen asks two more: risk() (B's live forecast, from ssh_risk) and scoreboard() (from ssh_backtests).

ClickHouse reads the tables of A and B (see soc/README.md) and never writes to them. The forecasts and the alert
levels are B's: `act` when the median total of the next 6 h reaches the threshold, `watch` when only the q90 does."""
import os

import numpy as np
import pandas as pd

from hack import data

FAILED = ("failed_password", "failed_invalid_user")  # what A counts as `failed` in ssh_hourly
ATTACKS = FAILED + ("invalid_user", "break_in_attempt")
HOUR = pd.Timedelta(hours=1)
HISTORY_HOURS = 72  # shown to the analyst


def level_of(median_total, q90_total, threshold):
    return "act" if median_total >= threshold else "watch" if q90_total >= threshold else "ok"


def _facts(events, distinct_ips, distinct_users):
    return {"window": "last 24 h", "attacks": int(sum(events.get(k, 0) for k in ATTACKS)),
            "event_mix": {k: int(v) for k, v in events.items()}, "distinct_ips": int(distinct_ips),
            "distinct_users_tried": int(distinct_users), "accepted_logins": int(events.get("accepted", 0)),
            "break_in_attempts": int(events.get("break_in_attempt", 0))}


def _stamp(t):
    return f"{t:%Y-%m-%d %H:%M:%S}"


class ClickHouse:
    name = "clickhouse"

    def __init__(self):
        self.c = data.client()
        self.runs, self.threshold = [], None

    def ticks(self):
        """Forecast origins to walk through: B's latest backtest, then the latest live forecast (no actuals yet).
        The live run is the newest one, as in B's view ssh_risk: soc.simulate writes a new one at each injection."""
        row = self.c.query("SELECT argMax(run_id, created), argMax(threshold, created), count() FROM ssh_backtests"
                           ).result_rows[0]
        if not row[2]:
            raise SystemExit("No backtest in ClickHouse: run `python -m soc.ingest` then `python -m soc.backtest`.")
        live = self.c.query("SELECT argMax(run_id, created) FROM ssh_forecasts WHERE kind = 'live'").result_rows[0][0]
        self.runs, self.threshold = [row[0]] + ([live] if live else []), float(row[1])
        rows = self.c.query("SELECT DISTINCT origin FROM ssh_forecasts WHERE run_id IN %(runs)s ORDER BY origin",
                            parameters={"runs": self.runs}).result_rows
        return [pd.Timestamp(r[0]) for r in rows]

    def candidates(self, t):
        """Networks at `act` or `watch` for the forecast made at `t`, campaign already running (as in B's backtest)."""
        p = {"runs": self.runs, "t": _stamp(t), "since": _stamp(t - 6 * HOUR), "thr": self.threshold}
        rows = self.c.query("""
            SELECT f.network, f.points, f.actual, h.last_6h FROM (
                SELECT network, arraySort(groupArray((ts, q10, median, q90))) AS points, sum(median) AS m, sum(q90) AS q,
                       if(countIf(actual IS NULL) = 0, sum(actual), NULL) AS actual
                FROM ssh_forecasts WHERE run_id IN %(runs)s AND origin = %(t)s GROUP BY network HAVING q >= %(thr)s) AS f
            INNER JOIN (SELECT network, sum(failed) AS last_6h FROM ssh_hourly
                        WHERE ts > %(since)s AND ts <= %(t)s GROUP BY network HAVING last_6h > 0) AS h
                ON h.network = f.network""", parameters=p).result_rows
        out = []
        for net, points, actual, last_6h in rows:
            fc = pd.DataFrame([x[1:] for x in points], columns=["q10", "median", "q90"],
                              index=pd.DatetimeIndex([x[0] for x in points]))
            out.append({"net": net, "level": level_of(fc["median"].sum(), fc["q90"].sum(), self.threshold),
                        "forecast": fc, "last_6h": int(last_6h), "threshold": self.threshold,
                        "actual_6h": None if actual is None else float(actual)})
        return out

    def candidate(self, t, net):
        """One network at `t` whatever its level, for a pass that was asked to look at it (the demo panel)."""
        p = {"runs": self.runs, "t": _stamp(t), "since": _stamp(t - 6 * HOUR), "net": net}
        points = self.c.query("""SELECT ts, q10, median, q90, actual FROM ssh_forecasts
            WHERE run_id IN %(runs)s AND origin = %(t)s AND network = %(net)s ORDER BY ts""", parameters=p).result_rows
        last_6h = self.c.query("""SELECT sum(failed) FROM ssh_hourly
            WHERE network = %(net)s AND ts > %(since)s AND ts <= %(t)s""", parameters=p).result_rows[0][0]
        fc, level, actual = None, "ok", None
        if points:
            fc = pd.DataFrame([x[1:4] for x in points], columns=["q10", "median", "q90"],
                              index=pd.DatetimeIndex([x[0] for x in points]))
            level = level_of(fc["median"].sum(), fc["q90"].sum(), self.threshold)
            if all(x[4] is not None for x in points):
                actual = float(sum(x[4] for x in points))
        return {"net": net, "level": level, "forecast": fc, "last_6h": int(last_6h or 0),
                "threshold": self.threshold, "actual_6h": actual}

    def signals(self, t, min_failed):
        """Possible compromises at `t`: an accepted login in the last 6 h from a /24 with failed attempts in 24 h."""
        p = {"day": _stamp(t - 23 * HOUR), "recent": _stamp(t - 5 * HOUR), "end": _stamp(t + HOUR), "min": min_failed,
             "failed": FAILED}
        rows = self.c.query("""
            SELECT network, countIf(kind = 'accepted' AND ts >= %(recent)s) AS a,
                   sumIf(attempts, kind IN %(failed)s) AS f, maxIf(ts, kind = 'accepted') AS last
            FROM ssh_events WHERE ts >= %(day)s AND ts < %(end)s
            GROUP BY network HAVING a > 0 AND f >= %(min)s""", parameters=p).result_rows
        return {net: {"accepted_logins": int(a), "failed_24h": int(f), "login_at": pd.Timestamp(last).isoformat()}
                for net, a, f, last in rows}

    def facts(self, net, t):
        """The 24 h up to and including the hour starting at `t`: nothing later is read."""
        p = {"net": net, "start": _stamp(t - 23 * HOUR), "end": _stamp(t + HOUR)}
        where = "FROM ssh_events WHERE network = %(net)s AND ts >= %(start)s AND ts < %(end)s"
        events = dict(self.c.query(f"SELECT kind, sum(attempts) {where} GROUP BY kind", parameters=p).result_rows)
        ips, users = self.c.query(f"SELECT uniqExact(ip), uniqExactIf(user, user != '') {where}",
                                  parameters=p).result_rows[0]
        return _facts(events, ips, users)

    def history(self, net, t):
        """Hourly failed attempts over the last 72 h, from the events: works for networks without a series too."""
        p = {"net": net, "start": _stamp(t - (HISTORY_HOURS - 1) * HOUR), "end": _stamp(t + HOUR), "failed": FAILED}
        rows = self.c.query("""SELECT toStartOfHour(ts) AS h, sumIf(attempts, kind IN %(failed)s) FROM ssh_events
            WHERE network = %(net)s AND ts >= %(start)s AND ts < %(end)s GROUP BY h""", parameters=p).result_rows
        index = pd.date_range(t - (HISTORY_HOURS - 1) * HOUR, t, freq="h")
        return pd.Series({pd.Timestamp(h): float(v) for h, v in rows}, dtype=float).reindex(index).fillna(0.0)

    def risk(self):
        """B's live forecast as the on-call screen needs it: every network that is not `ok`, with its 6 points,
        and the names of the `ok` ones."""
        rows = self.c.query("""SELECT network, origin, level, threshold, next_6h_q10, next_6h_median, next_6h_q90,
            last_6h, accepted_logins, run_id FROM ssh_risk""").result_rows
        if not rows:
            raise RuntimeError("ssh_risk is empty: there is no live forecast (run `python -m soc.backtest`).")
        at, run_id, threshold = pd.Timestamp(max(r[1] for r in rows)), rows[0][9], float(rows[0][3])
        flagged = [{"net": r[0], "level": r[2], "threshold": threshold, "q10": float(r[4]), "median": float(r[5]),
                    "q90": float(r[6]), "last_6h": int(r[7] or 0), "accepted_logins": int(r[8] or 0),
                    "forecast": None} for r in rows if r[2] != "ok"]
        names = [r["net"] for r in flagged]
        if names:
            points = self.c.query("""SELECT network, ts, q10, median, q90 FROM ssh_forecasts
                WHERE run_id = %(run)s AND network IN %(nets)s ORDER BY network, ts""",
                                  parameters={"run": run_id, "nets": names}).result_rows
            frame = pd.DataFrame(points, columns=["net", "ts", "q10", "median", "q90"])
            by_net = {net: g.set_index("ts")[["q10", "median", "q90"]] for net, g in frame.groupby("net")}
            for r in flagged:
                r["forecast"] = by_net.get(r["net"])
        return {"at": at, "run_id": run_id, "threshold": threshold, "rows": flagged,
                "quiet": [r[0] for r in rows if r[2] == "ok"]}

    def scoreboard(self):
        """The latest backtest, `act` rule against persistence (the last hour repeated), or None."""
        *values, n = self.c.query("""SELECT argMax(at_risk, created), argMax(caught_median, created),
            argMax(false_alarms_median, created), argMax(caught_persistence, created),
            argMax(false_alarms_persistence, created), argMax(held_out_hours, created), count()
            FROM ssh_backtests""").result_rows[0]
        keys = ("at_risk", "caught", "false_alarms", "caught_simple", "false_alarms_simple", "held_out_hours")
        return dict(zip(keys, map(int, values))) if n else None


class Fixture:
    """SYNTHETIC data (documentation and test IP ranges), in memory only. For development, never for results.
    Its forecast is a stand-in: the last hour repeated, with a band of half to one and a half times that."""
    name = "fixture"
    threshold = 100.0
    ESCALATING, WITH_LOGINS, QUIET = "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24"
    LOW_AND_SLOW = "198.18.0.0/24"  # a few failures, then a successful login: too small for any volume rule

    def __init__(self, days=28, extra=0):
        rng = np.random.default_rng(7)
        idx = pd.date_range("2000-01-01", periods=days * 24, freq="h")
        start = len(idx) - 7 * 24  # first replayed hour
        campaign = np.r_[np.linspace(5, 150, 12), np.linspace(120, 10, 6)]  # ramp then decay
        out = {}
        for net in (self.ESCALATING, self.WITH_LOGINS, self.QUIET, self.LOW_AND_SLOW):
            v = np.zeros(len(idx))
            if net in (self.ESCALATING, self.WITH_LOGINS):
                v[start - 4: start + 14] = campaign
                v = np.round(v * rng.uniform(0.8, 1.2, len(v)))
            elif net == self.QUIET:
                v = rng.poisson(0.2, len(idx)).astype(float)
            else:
                v[start - 3: start + 1] = 2
            out[net] = pd.Series(v, index=idx)
        for i in range(extra):  # scale test: many small networks
            out[f"10.{i // 250}.{i % 250}.0/24"] = pd.Series(rng.poisson(3, len(idx)).astype(float), index=idx)
        self._series = out
        self._logins = {self.WITH_LOGINS: [idx[start]] * 3, self.LOW_AND_SLOW: [idx[start + 1]]}
        self._ticks = list(idx[start:-6])

    def ticks(self):
        return self._ticks

    def candidates(self, t):
        out = []
        for net, s in self._series.items():
            last_6h, now = float(s.loc[t - 5 * HOUR: t].sum()), float(s.loc[t])
            if last_6h <= 0 or level_of(6 * now, 9 * now, self.threshold) == "ok":
                continue
            fc = pd.DataFrame({"q10": 0.5 * now, "median": now, "q90": 1.5 * now},
                              index=pd.date_range(t + HOUR, periods=6, freq="h"))
            out.append({"net": net, "level": level_of(6 * now, 9 * now, self.threshold), "forecast": fc,
                        "last_6h": int(last_6h), "threshold": self.threshold,
                        "actual_6h": float(s.loc[t + HOUR: t + 6 * HOUR].sum())})
        return out

    def candidate(self, t, net):
        s = self._series[net]
        now = float(s.loc[t])
        fc = pd.DataFrame({"q10": 0.5 * now, "median": now, "q90": 1.5 * now},
                          index=pd.date_range(t + HOUR, periods=6, freq="h"))
        return {"net": net, "level": level_of(6 * now, 9 * now, self.threshold), "forecast": fc,
                "last_6h": int(s.loc[t - 5 * HOUR: t].sum()), "threshold": self.threshold,
                "actual_6h": float(s.loc[t + HOUR: t + 6 * HOUR].sum())}

    def signals(self, t, min_failed):
        out = {}
        for net, logins in self._logins.items():
            recent = [x for x in logins if t - 5 * HOUR <= x <= t]
            failed = int(self._series[net].loc[t - 23 * HOUR: t].sum())
            if recent and failed >= min_failed:
                out[net] = {"accepted_logins": len(recent), "failed_24h": failed, "login_at": max(recent).isoformat()}
        return out

    def facts(self, net, t):
        n = int(self._series[net].loc[t - 23 * HOUR: t].sum())
        events = {"failed_password": int(n * 0.7), "invalid_user": n - int(n * 0.7)}
        accepted = sum(t - 23 * HOUR <= x <= t for x in self._logins.get(net, []))
        if accepted:
            events["accepted"] = accepted
        return _facts(events, min(n, 4), min(n, 25))

    def history(self, net, t):
        return self._series[net].loc[t - (HISTORY_HOURS - 1) * HOUR: t]

    def risk(self):
        """The forecast of one replayed hour stands in for the live one (SOC_FIXTURE_LIVE: which hour; -1 is calm)."""
        t = self._ticks[int(os.getenv("SOC_FIXTURE_LIVE") or 2)]
        rows = [{"net": c["net"], "level": c["level"], "threshold": self.threshold,
                 "q10": float(c["forecast"]["q10"].sum()), "median": float(c["forecast"]["median"].sum()),
                 "q90": float(c["forecast"]["q90"].sum()), "last_6h": c["last_6h"],
                 "accepted_logins": len(self._logins.get(c["net"], [])), "forecast": c["forecast"]}
                for c in self.candidates(t)]
        quiet = sorted(set(self._series) - {r["net"] for r in rows})
        return {"at": t, "run_id": "fixture-live", "threshold": self.threshold, "rows": rows, "quiet": quiet}

    def scoreboard(self):
        return None
