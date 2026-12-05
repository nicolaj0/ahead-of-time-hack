"""Attack simulator for the live demo: inject simulated OpenSSH lines after the end of the real log, rebuild the
hourly series, rerun the live forecast only, and show what `ssh_risk` (what the agents read) now says.

Usage:
  python -m soc.simulate escalation  [--start "2018-01-07 18:00"] [--hours 8] [--seed 1]
  python -m soc.simulate burst       [--hours 6]
  python -m soc.simulate distributed [--hours 8]
  python -m soc.simulate backup_job  [--hours 8]    # false positive
  python -m soc.simulate fading      [--hours 10]   # false positive
  python -m soc.simulate compromise  [--hours 8]    # P1
  python -m soc.simulate --reset     # remove every simulated line, back to the real log

Scenarios (attackers only use RFC 5737 documentation ranges, recognisable at a glance):
  escalation   203.0.113.0/24, 3 IPs, brute force ramping from a few attempts/h to ~500/h: should end in `act`
  burst        198.51.100.0/24, one IP, one very high hour then silence: should not end in `act`
  distributed  192.0.2.0/24, many IPs, low and slow: `watch` at most
  backup_job   198.51.100.0/24, FALSE POSITIVE: a backup job retries a stale password (one host, one known user,
               ~80/h) while the admins of the same /24 log in fine: `act`, but block is refused (accepted logins)
  fading       203.0.113.0/24, a big campaign already dying out (500/h, then -20 % an hour): still `act` on volume,
               but the proportionate answer is a rate limit, not the block escalation gets
  compromise   192.0.2.0/24, credential stuffing (many usernames, low volume) then an accepted password for
               `oracle`: a P1 possible compromise whatever the level; never left at monitor

Simulated lines are real OpenSSH lines in the format of the log, with hostname SIMLAB instead of LabSZ and
line_no >= 100_000_000 in ssh_raw, so they can always be told apart and removed (--reset).

Never mixed with the evidence: this script only writes ssh_raw (marked lines), rebuilds the derived tables and
writes a live forecast. It never runs the backtest and never writes ssh_backtests. Do not run the full
`python -m soc.backtest` while simulated lines are loaded (it refuses to): reset first.
"""
import argparse
import datetime as dt
import random
import time

from hack import data
from soc import backtest, ingest

SIM_LINE_NO = 100_000_000
HOST = "SIMLAB"
TOP = 150  # same as soc.ingest's default
START = dt.datetime(2018, 1, 7, 18)  # first hour after the real log
CLEAN = {"ssh_events": 542860, "hourly_networks": 147, "hourly_hours": 684}


def stamp(t):
    """Syslog timestamp as in the log: 'Jan  7 18:00:05' (no year, day padded with a space)."""
    return f"{t:%b} {t.day:>2} {t:%H:%M:%S}"


class Log:
    def __init__(self, rng):
        self.rng, self.lines, self.attempts, self.pid = rng, [], 0, 31000 + rng.randrange(1000)
        self.logins = 0

    def add(self, t, pid, msg):
        self.lines.append((t, f"{stamp(t)} {HOST} sshd[{pid}]: {msg}"))

    def session(self, t, ip, user, n, valid=None):
        """One SSH connection from `ip` trying `user` with `n` passwords (n failed attempts), like the real log.
        `valid`: the account exists on the server (default: root only)."""
        self.pid += 1
        pid, port, r = self.pid, self.rng.randrange(30000, 65000), self.rng
        valid = user == "root" if valid is None else valid
        if not valid:
            self.add(t, pid, f"Invalid user {user} from {ip}")
            self.add(t, pid, f"input_userauth_request: invalid user {user} [preauth]")
        self.add(t, pid, "pam_unix(sshd:auth): check pass; user unknown" if not valid else
                 f"pam_unix(sshd:auth): authentication failure; logname= uid=0 euid=0 tty=ssh ruser= rhost={ip}  user={user}")
        target = f"invalid user {user}" if not valid else user
        t2 = t + dt.timedelta(seconds=2)
        self.add(t2, pid, f"Failed password for {target} from {ip} port {port} ssh2")
        if n > 1:
            t2 += dt.timedelta(seconds=r.randint(4, 12))
            self.add(t2, pid, f"message repeated {n - 1} times: [ Failed password for {target} from {ip} port {port} ssh2]")
        self.add(t2 + dt.timedelta(seconds=1), pid, f"Received disconnect from {ip}: 11: Bye Bye [preauth]")
        self.attempts += n

    def hour(self, t0, ips, users, total, valid=None):
        """Spread `total` failed attempts over one hour, in connections of 1 to 6 attempts."""
        while total > 0:
            n = min(total, self.rng.randint(1, 6))
            t = t0 + dt.timedelta(seconds=self.rng.randrange(3600 - 30))
            self.session(t, self.rng.choice(ips), self.rng.choice(users), n, valid)
            total -= n

    def login(self, t, ip, user, method="password"):
        """A successful login, as in the real log: Accepted, then the PAM session."""
        self.pid += 1
        port = self.rng.randrange(30000, 65000)
        self.add(t, self.pid, f"Accepted {method} for {user} from {ip} port {port} ssh2")
        self.add(t, self.pid, f"pam_unix(sshd:session): session opened for user {user} by (uid=0)")
        self.logins += 1

    def quiet_mark(self, t0, ip):
        """A closed connection without any login attempt: extends the hourly grid to this hour (0 failed attempts)."""
        self.pid += 1
        t = t0 + dt.timedelta(minutes=self.rng.randrange(50))
        self.add(t, self.pid, f"Connection closed by {ip} [preauth]")


USERS = ["root", "root", "admin", "test", "oracle"]


def escalation(log, start, hours, rng):
    ips = [f"203.0.113.{x}" for x in rng.sample(range(10, 250), 3)]
    # a few attempts/h, then ramping to ~500/h over the last hours
    for h in range(hours):
        level = 5 * (500 / 5) ** (h / max(hours - 1, 1))
        log.hour(start + dt.timedelta(hours=h), ips[:1 + min(2, h // 2)], USERS, int(level * rng.uniform(0.85, 1.15)))
    return "203.0.113.0/24"


def burst(log, start, hours, rng):
    ip = f"198.51.100.{rng.randrange(10, 250)}"
    log.hour(start, [ip], USERS, 600)  # one very high hour...
    log.quiet_mark(start + dt.timedelta(hours=hours - 1), ip)  # ...then silence until the last hour
    return "198.51.100.0/24"


def distributed(log, start, hours, rng):
    ips = [f"192.0.2.{x}" for x in rng.sample(range(2, 254), 40)]
    for h in range(hours):
        log.hour(start + dt.timedelta(hours=h), ips, USERS, rng.randint(8, 14))
    return "192.0.2.0/24"


def backup_job(log, start, hours, rng):
    """False positive: a nightly backup job with a stale password retries all night from one host, as the known
    `backup` account, while two admin workstations of the same /24 log in with their keys. The volume says `act`,
    but blocking the /24 would lock the admins out: the guardrail refuses block (accepted logins)."""
    job, admins = "198.51.100.20", ["198.51.100.7", "198.51.100.8"]
    for h in range(hours):
        t0 = start + dt.timedelta(hours=h)
        log.hour(t0, [job], ["backup"], int(80 * rng.uniform(0.9, 1.1)), valid=True)
        for _ in range(rng.randint(1, 2)):
            log.login(t0 + dt.timedelta(seconds=rng.randrange(3600 - 30)), rng.choice(admins),
                      rng.choice(["admin", "backup"]), "publickey")
    return "198.51.100.0/24"


def fading(log, start, hours, rng):
    """A big campaign that is already dying out (500/h, then -20 % an hour). The forecast follows the decline but
    the median of the next 6 h still reaches the threshold: `act`, yet a rate limit is enough, not a block."""
    ips = [f"203.0.113.{x}" for x in rng.sample(range(10, 250), 3)]
    for h in range(hours):
        level = 500 * 0.8 ** h  # 500, 400, 320, 256, 205, 164, 131, 105, 84, 67
        log.hour(start + dt.timedelta(hours=h), ips, USERS, max(1, int(level * rng.uniform(0.9, 1.1))))
    return "203.0.113.0/24"


def compromise(log, start, hours, rng):
    """Credential stuffing, low and slow (20 usernames, ~6 attempts an hour from 5 IPs), then one accepted
    password for `oracle` in the last hour from one of them: a P1 possible compromise, whatever the level."""
    ips = [f"192.0.2.{x}" for x in rng.sample(range(2, 254), 5)]
    users = ["admin", "test", "oracle", "postgres", "git", "ubuntu", "user", "support", "guest", "ftp", "mysql",
             "pi", "deploy", "jenkins", "nagios", "www", "tomcat", "hadoop", "dev", "backup"]
    for h in range(hours):
        log.hour(start + dt.timedelta(hours=h), ips, users, rng.randint(4, 8))
    last = start + dt.timedelta(hours=hours - 1)
    log.login(last + dt.timedelta(minutes=rng.randrange(40, 55)), ips[0], "oracle")
    return "192.0.2.0/24"


SCENARIOS = {"escalation": (escalation, 8), "burst": (burst, 6), "distributed": (distributed, 8),
             "backup_job": (backup_job, 8), "fading": (fading, 10), "compromise": (compromise, 8)}


def rebuild_and_forecast(c, timings):
    t = time.perf_counter()
    ingest.build(c, TOP)  # same SQL as the ingest: parse, networks (simulated ones forced selected), hourly grid
    timings["rebuild"] = time.perf_counter() - t
    t = time.perf_counter()
    r = backtest.run(c=c, live_only=True)  # live forecast only: no backtest, ssh_backtests untouched
    timings["live forecast"] = time.perf_counter() - t
    return r


def show(c, network=None, out=print):
    cols = "network, level, round(next_6h_median, 1), round(next_6h_q90, 1), last_6h, ips, invalid_users"
    head = "network | level | next_6h_median | next_6h_q90 | last_6h | ips | invalid_users"
    if network:
        out(f"\nssh_risk for the injected network ({head}):")
        for r in c.query(f"SELECT {cols} FROM ssh_risk WHERE network = %(n)s", parameters={"n": network}).result_rows:
            out("  ", r)
    out(f"\nssh_risk top 5 ({head}):")
    for r in c.query(f"SELECT {cols} FROM ssh_risk ORDER BY next_6h_median DESC LIMIT 5").result_rows:
        out("  ", r)
    out("levels:", c.query("SELECT level, count() FROM ssh_risk GROUP BY level ORDER BY level").result_rows)


def state(c):
    q = lambda sql: c.query(sql).result_rows[0]
    return dict(sim_lines=q(f"SELECT count() FROM ssh_raw WHERE line_no >= {SIM_LINE_NO}")[0],
                ssh_events=q("SELECT count() FROM ssh_events")[0],
                hourly=q("SELECT uniqExact(network), uniqExact(ts), min(ts), max(ts) FROM ssh_hourly"),
                backtests=q("SELECT count(), argMax(run_id, created) FROM ssh_backtests"))


def inject(c, name, start, hours, seed, out=print):
    """Inject one scenario, rebuild, live forecast; prints with `out`. Returns a result dict (see run_scenario)."""
    fn, default_hours = SCENARIOS[name]
    hours = hours or default_hours
    if start < START:
        raise SystemExit("--start must be after the end of the real log (2018-01-07 18:00 or later)")
    timings, t = {}, time.perf_counter()
    rng = random.Random(seed)
    log = Log(rng)
    network = fn(log, start, hours, rng)
    log.lines.sort(key=lambda x: x[0])
    first = max(SIM_LINE_NO, c.query("SELECT max(line_no) + 1 FROM ssh_raw").result_rows[0][0])
    c.insert("ssh_raw", [[first + i, s] for i, (_, s) in enumerate(log.lines)], column_names=["line_no", "line"])
    timings["inject"] = time.perf_counter() - t
    out(f"{name}: {network}, {hours} h from {start:%Y-%m-%d %H:%M}, {len(log.lines)} lines, "
        f"{log.attempts} failed attempts, {log.logins} accepted logins")
    out("  e.g.", log.lines[len(log.lines) // 2][1])
    r = rebuild_and_forecast(c, timings)
    per_hour = c.query("SELECT ts, failed FROM ssh_hourly WHERE network = %(n)s AND ts >= toDateTime(%(s)s) ORDER BY ts",
                       parameters={"n": network, "s": f"{start:%Y-%m-%d %H:%M:%S}"}).result_rows
    out("hourly failed attempts:", [f for _, f in per_hour])
    out(f"live run {r['run_id']} from {r['origin']}, {r['networks']} networks")
    show(c, network, out)
    return dict(scenario=name, network=network, start=start, hours=hours, lines=len(log.lines),
                attempts=log.attempts, logins=log.logins, hourly=[f for _, f in per_hour], run_id=r["run_id"], origin=r["origin"],
                risk=risk_row(c, network), timings=timings)


def reset(c, out=print):
    """Remove every simulated line, rebuild, live forecast; prints with `out`. Returns ok, state and timings."""
    timings, t = {}, time.perf_counter()
    c.command(f"ALTER TABLE ssh_raw DELETE WHERE line_no >= {SIM_LINE_NO} SETTINGS mutations_sync = 2")
    timings["delete"] = time.perf_counter() - t
    rebuild_and_forecast(c, timings)
    s = state(c)
    ok = (s["sim_lines"] == 0 and s["ssh_events"] == CLEAN["ssh_events"]
          and s["hourly"][:2] == (CLEAN["hourly_networks"], CLEAN["hourly_hours"]))
    out("state:", s)
    out("clean state (ssh_events 542860, ssh_hourly 147 networks x 684 hours):", "OK" if ok else "MISMATCH")
    show(c, out=out)
    return dict(ok=ok, state=s, timings=timings)


# Called from Python (the console's demo panel): same work as the CLI, nothing printed, a result dict returned.
def loaded(c):
    """Number of simulated lines in ssh_raw (0 = the real log only)."""
    return c.query(f"SELECT count() FROM ssh_raw WHERE line_no >= {SIM_LINE_NO}").result_rows[0][0]


def risk_row(c, network):
    """The network's row of ssh_risk (what the agents read) as a dict, or None."""
    r = c.query("SELECT network, level, next_6h_median, next_6h_q90, last_6h, ips, invalid_users, origin, run_id "
                "FROM ssh_risk WHERE network = %(n)s", parameters={"n": network})
    return dict(zip(r.column_names, r.result_rows[0])) if r.result_rows else None


def run_scenario(name, start=START, hours=None, seed=1, c=None):
    """Inject scenario `name` after the end of the real log. Returns network, lines, attempts, hourly, run_id,
    origin (of the new live forecast), risk (the network's ssh_risk row), timings and total (seconds)."""
    c = c or data.client()
    t = time.perf_counter()
    return {**inject(c, name, start, hours, seed, out=lambda *_: None), "total": time.perf_counter() - t}


def reset_scenarios(c=None):
    """Back to the real log. Returns ok (clean counts), state, timings and total (seconds)."""
    c = c or data.client()
    t = time.perf_counter()
    return {**reset(c, out=lambda *_: None), "total": time.perf_counter() - t}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("scenario", nargs="?", choices=sorted(SCENARIOS))
    ap.add_argument("--reset", action="store_true", help="remove every simulated line and rebuild")
    ap.add_argument("--start", default="2018-01-07 18:00", help="first simulated hour (UTC, after the real log)")
    ap.add_argument("--hours", type=int, default=None, help="scenario length in hours (default per scenario)")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    if not a.reset and not a.scenario:
        ap.error("give a scenario or --reset")
    c = data.client()
    t = time.perf_counter()
    r = reset(c) if a.reset else inject(c, a.scenario, dt.datetime.fromisoformat(a.start), a.hours, a.seed)
    timings = r["timings"]
    print("\ntimings:", ", ".join(f"{k} {v:.1f} s" for k, v in timings.items()),
          f"| total {time.perf_counter() - t:.1f} s")


if __name__ == "__main__":
    main()
