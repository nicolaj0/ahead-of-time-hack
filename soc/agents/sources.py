"""Where the SOC agents get their data: ClickHouse (workstream A), or a synthetic fixture used until A lands.

Contract with A: hourly series `net:<a.b.c.0/24>` in `series`, raw events in `ssh_events` (ts, net, ip, event, user).
The log never stops growing, so every read is bounded by a time window."""
import numpy as np
import pandas as pd

from hack import data

ATTACK_EVENTS = ("failed_password", "invalid_user", "break_in", "auth_failure")
HOUR = pd.Timedelta(hours=1)


def _facts(events, attacks, distinct_ips, distinct_users):
    return {"window": "last 24 h", "attacks": int(attacks), "event_mix": {k: int(v) for k, v in events.items()},
            "distinct_ips": int(distinct_ips), "distinct_users_tried": int(distinct_users),
            "accepted_logins": int(events.get("accepted", 0)), "break_in_attempts": int(events.get("break_in", 0))}


def _stamp(t):
    return f"{t:%Y-%m-%d %H:%M:%S}"


class ClickHouse:
    name = "clickhouse"

    def __init__(self):
        self.c = data.client()

    def end(self):
        """Last hour present in the data."""
        n, last = self.c.query("SELECT count(), max(ts) FROM series WHERE series LIKE 'net:%'").result_rows[0]
        if not n:
            raise SystemExit("No net:* series in ClickHouse yet (workstream A). Use --fixture meanwhile.")
        return pd.Timestamp(last).tz_localize(None)

    def series(self, end, hours, active_hours):
        """{network: hourly attack counts over the last `hours`}, only networks active in the last `active_hours`."""
        p = {"start": _stamp(end - hours * HOUR), "active": _stamp(end - active_hours * HOUR), "end": _stamp(end)}
        df = self.c.query_df("""SELECT series, ts, value FROM series FINAL
            WHERE series LIKE 'net:%%' AND ts > %(start)s AND ts <= %(end)s AND series IN
              (SELECT series FROM series WHERE series LIKE 'net:%%' AND ts > %(active)s AND value > 0)
            ORDER BY series, ts""", parameters=p)
        index = pd.date_range(end - (hours - 1) * HOUR, end, freq="h")
        if df.empty:
            return {}
        return {n.removeprefix("net:"): data.series_from_frame(g, "ts", "value", "h").reindex(index).fillna(0)
                for n, g in df.groupby("series", observed=True)}

    def signals(self, t, min_failed):
        """Possible compromises at `t`: accepted login in the last 6 h from a network with failures in the last 24 h."""
        p = {"day": _stamp(t - 23 * HOUR), "recent": _stamp(t - 5 * HOUR), "end": _stamp(t + HOUR), "min": min_failed}
        rows = self.c.query(f"""SELECT net, countIf(event = 'accepted' AND ts >= %(recent)s) AS a,
              countIf(event IN {ATTACK_EVENTS}) AS f, maxIf(ts, event = 'accepted') AS last
            FROM ssh_events WHERE ts >= %(day)s AND ts < %(end)s AND net != ''
            GROUP BY net HAVING a > 0 AND f >= %(min)s ORDER BY a DESC""", parameters=p).result_rows
        return {net: {"accepted_logins": int(a), "failed_24h": int(f), "login_at": pd.Timestamp(last).isoformat()}
                for net, a, f, last in rows}

    def facts(self, net, t):
        """The 24 h up to and including the hour starting at `t`: nothing later is read."""
        p = {"net": net, "start": _stamp(t - 23 * HOUR), "end": _stamp(t + HOUR)}
        where = "FROM ssh_events WHERE net = %(net)s AND ts >= %(start)s AND ts < %(end)s"
        events = dict(self.c.query(f"SELECT event, count() {where} GROUP BY event", parameters=p).result_rows)
        ips, users = self.c.query(f"SELECT uniqExactIf(ip, ip != ''), uniqExactIf(user, user != '') {where}",
                                  parameters=p).result_rows[0]
        return _facts(events, sum(events.get(e, 0) for e in ATTACK_EVENTS), ips, users)


class Fixture:
    """SYNTHETIC data (documentation and test IP ranges), in memory only. For development, never for results."""
    name = "fixture"
    ESCALATING, WITH_LOGINS, QUIET = "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24"
    LOW_AND_SLOW = "198.18.0.0/24"  # a few failures, then a successful login: too small for any volume rule

    def __init__(self, days=28, extra=0):
        rng = np.random.default_rng(7)
        idx = pd.date_range("2000-01-01", periods=days * 24, freq="h")
        start = len(idx) - 7 * 24  # first replayed hour
        out = {}
        for net in (self.ESCALATING, self.WITH_LOGINS, self.QUIET, self.LOW_AND_SLOW):
            v = np.zeros(len(idx))
            if net in (self.ESCALATING, self.WITH_LOGINS):
                for day in range(2, days - 7, 3):  # earlier campaigns: ramp then decay
                    v[day * 24: day * 24 + 18] = np.r_[np.linspace(5, 150, 12), np.linspace(120, 10, 6)]
                v[start - 4: start + 14] = np.r_[np.linspace(5, 150, 12), np.linspace(120, 10, 6)]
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

    def end(self):
        return next(iter(self._series.values())).index[-1]

    def series(self, end, hours, active_hours):
        return {n: s.loc[end - (hours - 1) * HOUR: end] for n, s in self._series.items()
                if s.loc[end - (active_hours - 1) * HOUR: end].sum() > 0}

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
        return _facts(events, n, min(n, 4), min(n, 25))
