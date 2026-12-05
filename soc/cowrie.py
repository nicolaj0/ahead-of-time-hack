"""Live honeypot: feed the events of a local Cowrie SSH honeypot into the same pipeline as the simulator.

Usage (ClickHouse from the env, as soc.simulate; Cowrie running as the container `cowrie`, see soc/README.md):
  python -m soc.cowrie --follow        # poll Cowrie every 2 s, feed each new login attempt, rebuild, live forecast
  python -m soc.cowrie [--since 15]    # one shot: the events of the last 15 minutes
  python -m soc.cowrie --reset         # remove the Cowrie lines, rebuild, check the clean counts
  add --yes to write to a non-local ClickHouse (the demo base on Cloud): refused without it

What it does to each Cowrie event (JSON log read with `docker cp`, the image has no shell):
  cowrie.login.failed   -> "Failed password for [invalid user ]X from 192.0.2.250 port P ssh2"
  cowrie.login.success  -> "Accepted password for X from 192.0.2.250 port P ssh2" (+ PAM session line)
  cowrie.session.closed -> "Connection closed by 192.0.2.250 port P"
  - only eventid, timestamp, session, src_port and username are read: the `password` field, and the `message`
    field (which repeats the password), are never read, so no password reaches ClickHouse;
  - the source address becomes 192.0.2.250 (RFC 5737, already one of the simulated networks), whatever Cowrie saw;
  - the time is replayed on the demo hour: 2018-01-07 18:00 + the time elapsed since the first event kept, so the
    events land right after the real log (the syslog stamp has no year, see soc/ingest.py);
  - lines go to ssh_raw with hostname COWRIE and line_no >= 150_000_000 (inside the simulator's range, so
    `soc.simulate --reset` removes them too), then the derived tables are rebuilt and the live forecast rerun, as
    soc.simulate does: never the full backtest, never ssh_backtests.

What it shows: a real SSH login accepted after failed attempts is a P1 possible compromise on the on-call screen,
triaged by the agents. Detection and triage only: a few minutes of one source are one hourly point, nothing for
the forecast to extrapolate. Never run the simulator's `compromise` scenario at the same time (same /24).
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import time

from hack import data
from soc import simulate

COWRIE_LINE_NO = 150_000_000  # simulator lines start at 100_000_000; ours sit above, still removed by --reset
HOST = "COWRIE"
SRC_IP = "192.0.2.250"
NETWORK = "192.0.2.0/24"
START = simulate.START  # 2018-01-07 18:00, first hour after the real log
CONTAINER = "cowrie"
LOG_PATH = "/cowrie/cowrie-git/var/log/cowrie/cowrie.json"
VALID_USERS = {"root"}  # accounts that "exist": others are logged as invalid users, as OpenSSH does
KEEP = ("eventid", "timestamp", "session", "src_port", "username")  # never `password`, never `message`
EVENTS = ("cowrie.login.failed", "cowrie.login.success", "cowrie.session.closed")


def parse_ts(s):
    """Cowrie's timestamp, ISO 8601 UTC with microseconds and a Z: '2026-12-05T14:07:12.005750Z'."""
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(dt.timezone.utc).replace(tzinfo=None)


def read_events(lines):
    """The events we use, from Cowrie's JSON lines, reduced to the KEEP fields (no password), in time order."""
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue  # a line being written while copied
        if e.get("eventid") in EVENTS:
            out.append({k: e.get(k) for k in KEEP})
    return sorted(out, key=lambda e: e["timestamp"])


def to_lines(events, since=None, start=START):
    """OpenSSH syslog lines (demo time, documentation address), one list entry per line, in order.
    `since`: ignore events before this UTC time (naive datetime)."""
    kept = [e for e in events if since is None or parse_ts(e["timestamp"]) >= since]
    if not kept:
        return []
    first = parse_ts(kept[0]["timestamp"])
    out = []
    for e in kept:
        t = start + (parse_ts(e["timestamp"]) - first)
        pid = 20000 + int(str(e.get("session") or "0")[:4] or "0", 16) % 30000
        port = int(e.get("src_port") or 0)
        user = str(e.get("username") or "")
        head = f"{simulate.stamp(t)} {HOST} sshd[{pid}]: "
        if e["eventid"] == "cowrie.login.failed":
            if user in VALID_USERS:
                out.append(head + f"Failed password for {user} from {SRC_IP} port {port} ssh2")
            else:
                out.append(head + f"Invalid user {user} from {SRC_IP}")
                out.append(head + f"Failed password for invalid user {user} from {SRC_IP} port {port} ssh2")
        elif e["eventid"] == "cowrie.login.success":
            out.append(head + f"Accepted password for {user} from {SRC_IP} port {port} ssh2")
            out.append(head + f"pam_unix(sshd:session): session opened for user {user} by (uid=0)")
        else:
            out.append(head + f"Connection closed by {SRC_IP} port {port}")
    return out


def fetch(container=CONTAINER):
    """Cowrie's JSON log, copied out of the container (distroless image: no shell, no tail). [] if none yet."""
    with tempfile.TemporaryDirectory() as d:
        dest = os.path.join(d, "cowrie.json")
        r = subprocess.run(["docker", "cp", f"{container}:{LOG_PATH}", dest], capture_output=True, text=True)
        if r.returncode != 0:
            if "Could not find the file" in r.stderr:
                return []  # no connection yet: Cowrie creates the file on the first event
            raise SystemExit(f"docker cp failed: {r.stderr.strip()}")
        with open(dest, encoding="utf-8") as f:
            return f.read().splitlines()


def target():
    """(host, 'local' or 'cloud') of the ClickHouse the env points at, as hack.data.client() uses it."""
    host = os.getenv("CLICKHOUSE_HOST", "")
    return host, "local" if host in ("localhost", "127.0.0.1", "::1") else "cloud"


def confirm(yes, out=print):
    """Say where we write; on any host but localhost (the team's shared base), refuse without --yes."""
    host, kind = target()
    out(f"writing to {host} ({kind})")
    if kind != "local" and not yes:
        raise SystemExit(f"{host} is not a local ClickHouse: it rebuilds the shared ssh_events, ssh_networks and "
                         "ssh_hourly. Add --yes if this is the demo base and nobody else is using it.")


def guard(c):
    """Refuse to mix: no simulated scenario loaded (its hours would put ours in the past, and `compromise` uses the
    same /24), and nothing else in 192.0.2.0/24 outside our range."""
    sim = c.query(f"SELECT count() FROM ssh_raw WHERE line_no >= {simulate.SIM_LINE_NO} "
                  f"AND line_no < {COWRIE_LINE_NO}").result_rows[0][0]
    if sim:
        raise SystemExit(f"{sim} simulated lines are loaded: python -m soc.simulate --reset first.")
    other = c.query("SELECT count() FROM ssh_events WHERE network = %(n)s AND line_no < %(l)s",
                    parameters={"n": NETWORK, "l": COWRIE_LINE_NO}).result_rows[0][0]
    if other:
        raise SystemExit(f"{other} events of {NETWORK} come from another source: reset before feeding Cowrie.")


def reset(c, out=print):
    """Delete our own range only, rebuild, live forecast, check the clean counts (as soc.simulate.reset)."""
    timings, t = {}, time.perf_counter()
    c.command(f"ALTER TABLE ssh_raw DELETE WHERE line_no >= {COWRIE_LINE_NO} SETTINGS mutations_sync = 2")
    timings["delete"] = time.perf_counter() - t
    simulate.rebuild_and_forecast(c, timings)
    s = simulate.state(c)
    clean = simulate.CLEAN
    ok = (loaded(c) == 0 and s["sim_lines"] == 0 and s["ssh_events"] == clean["ssh_events"]
          and s["hourly"][:2] == (clean["hourly_networks"], clean["hourly_hours"]))
    out("state:", s)
    out(f"Cowrie lines left: {loaded(c)}")
    out("clean state (ssh_events 542860, ssh_hourly 147 networks x 684 hours):", "OK" if ok else
        "MISMATCH" + (" (other simulated lines are loaded: python -m soc.simulate --reset)" if s["sim_lines"] else ""))
    out("timings:", ", ".join(f"{k} {v:.1f} s" for k, v in timings.items()))
    return ok


def loaded(c):
    return c.query(f"SELECT count() FROM ssh_raw WHERE line_no >= {COWRIE_LINE_NO}").result_rows[0][0]


def write(c, lines, already):
    """Insert lines[already:] (the file only grows, so earlier lines keep their line_no). Returns len(lines)."""
    new = lines[already:]
    if new:
        c.insert("ssh_raw", [[COWRIE_LINE_NO + already + i, s] for i, s in enumerate(new)],
                 column_names=["line_no", "line"])
    return len(lines)


def feed(c, lines, already=0, out=print):
    """Write the new lines, rebuild, live forecast, print the P1 view of 192.0.2.0/24. Returns the line count."""
    timings, t = {}, time.perf_counter()
    n = write(c, lines, already)
    timings["inject"] = time.perf_counter() - t
    r = simulate.rebuild_and_forecast(c, timings)
    kinds = dict(c.query("SELECT kind, sum(attempts) FROM ssh_events WHERE network = %(n)s AND line_no >= %(l)s "
                         "GROUP BY kind", parameters={"n": NETWORK, "l": COWRIE_LINE_NO}).result_rows)
    out(f"{n - already} new lines ({n} in all) | {NETWORK}: {kinds.get('failed_password', 0) + kinds.get('failed_invalid_user', 0)} "
        f"failed, {kinds.get('accepted', 0)} accepted | live run {r['run_id']} from {r['origin']} | "
        + ", ".join(f"{k} {v:.1f} s" for k, v in timings.items()))
    if kinds.get("accepted") and kinds.get("failed_password", 0) + kinds.get("failed_invalid_user", 0) >= 5:
        out(f"  -> accepted login after failed attempts: P1 possible compromise expected on the on-call screen "
            f"(refreshes every 15 s) at {dt.datetime.now():%H:%M:%S}")
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--follow", action="store_true", help="keep polling Cowrie and feed new events (Ctrl+C to stop)")
    ap.add_argument("--since", type=float, default=15,
                    help="one shot: minutes of Cowrie events to take (default 15); --follow takes only new ones")
    ap.add_argument("--reset", action="store_true", help="remove the Cowrie lines only, rebuild, check clean counts")
    ap.add_argument("--yes", action="store_true", help="allow a non-local ClickHouse (the demo base on Cloud)")
    ap.add_argument("--every", type=float, default=2, help="--follow: seconds between two reads (default 2)")
    ap.add_argument("--container", default=CONTAINER)
    a = ap.parse_args()
    confirm(a.yes)
    c = data.client()
    if a.reset:
        sys.exit(0 if reset(c) else 1)
    guard(c)
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    if not a.follow:
        c.command(f"ALTER TABLE ssh_raw DELETE WHERE line_no >= {COWRIE_LINE_NO} SETTINGS mutations_sync = 2")
        lines = to_lines(read_events(fetch(a.container)), since=now - dt.timedelta(minutes=a.since))
        if not lines:
            print(f"No Cowrie login event in the last {a.since:g} minutes.")
            return
        feed(c, lines)
        return
    if loaded(c):
        raise SystemExit("Cowrie lines are already loaded: run python -m soc.cowrie --reset first.")
    print(f"Following Cowrie ({a.container}) from {now:%H:%M:%S} UTC: new login attempts on 127.0.0.1:2222 go to "
          f"ssh_raw as {SRC_IP}, replayed from {START:%Y-%m-%d %H:%M}. Ctrl+C to stop.")
    done = 0
    try:
        while True:
            lines = to_lines(read_events(fetch(a.container)), since=now)
            if len(lines) > done:
                done = feed(c, lines, done)
            time.sleep(a.every)
    except KeyboardInterrupt:
        print(f"\nStopped. {done} Cowrie lines loaded: python -m soc.cowrie --reset when the demo is over.")


if __name__ == "__main__":
    main()
