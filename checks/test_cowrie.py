"""The Cowrie collector (soc/cowrie.py): a fixture of Cowrie JSON events, without any real password, is converted to
OpenSSH lines, then fed to a LOCAL ClickHouse with the real log loaded: the lines must parse in the existing SQL to
the right kinds, and the harness must raise a P1 for 192.0.2.0/24 (mock agents, tracing off). Always ends with the
database reset.

  python checks/test_cowrie.py --offline     # conversion only, no database
  CLICKHOUSE_HOST=localhost CLICKHOUSE_PORT=18123 CLICKHOUSE_SECURE=0 CLICKHOUSE_PASSWORD=... \
  python checks/test_cowrie.py

Refuses any other host: it writes ssh_raw and the derived tables."""
import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OFFLINE = "--offline" in sys.argv
if not OFFLINE and os.getenv("CLICKHOUSE_HOST") not in ("localhost", "127.0.0.1"):
    sys.exit("Local ClickHouse only: set CLICKHOUSE_HOST=localhost (and PORT, SECURE=0, PASSWORD), or --offline.")
os.environ.update(MISTRAL_MOCK="1", LANGFUSE_TRACING_ENABLED="false", LANGFUSE_PUBLIC_KEY="", LANGFUSE_SECRET_KEY="")
os.environ.pop("SOC_FIXTURE", None)

from soc import cowrie  # noqa: E402

SENTINEL = "never-read-sentinel"  # stands where Cowrie writes the typed password: it must not reach any line


def event(eid, ts, session, port, user=None):
    e = {"eventid": eid, "timestamp": ts, "session": session, "src_ip": "172.17.0.1", "src_port": port,
         "sensor": "fixture", "message": f"login attempt [{user}/{SENTINEL}]"}
    if user is not None:
        e.update(username=user, password=SENTINEL)
    return json.dumps(e)


# Two connections of 3 failed attempts (root, then an unknown user), then an accepted login, as in the demo.
FIXTURE = [
    event("cowrie.session.connect", "2026-12-05T14:07:12.005750Z", "cc978f6ab906", 53854),
    event("cowrie.client.version", "2026-12-05T14:07:12.012441Z", "cc978f6ab906", 53854),
    *[event("cowrie.login.failed", f"2026-12-05T14:07:1{2 + i}.107961Z", "cc978f6ab906", 53854, "root")
      for i in range(3)],
    event("cowrie.session.closed", "2026-12-05T14:07:15.256665Z", "cc978f6ab906", 53854),
    *[event("cowrie.login.failed", f"2026-12-05T14:07:2{i}.372158Z", "80eb41c0f24d", 53862, "admin")
      for i in range(3)],
    event("cowrie.session.closed", "2026-12-05T14:07:24.704129Z", "80eb41c0f24d", 53862),
    "{not json, a line being written",
    event("cowrie.login.success", "2026-12-05T14:09:18.939193Z", "875042f4b150", 53872, "root"),
    event("cowrie.command.input", "2026-12-05T14:09:18.943480Z", "875042f4b150", 53872),
    event("cowrie.session.closed", "2026-12-05T14:09:18.948736Z", "875042f4b150", 53872),
]

events = cowrie.read_events(FIXTURE)
assert all(set(e) == set(cowrie.KEEP) for e in events), "only the KEEP fields are read"
lines = cowrie.to_lines(events)
text = "\n".join(lines)
assert SENTINEL not in text and "password]" not in text, "no password in the produced lines"
assert "172.17.0.1" not in text and all(f"{cowrie.SRC_IP}" in s or "session opened" in s for s in lines)
assert lines[0].startswith("Jan  7 18:00:00 COWRIE sshd["), lines[0]
assert any(s.startswith("Jan  7 18:02:06 ") and "Accepted password for root from 192.0.2.250 port 53872" in s
           for s in lines), "accepted login replayed 2 min 6 s after the first event"
assert sum("Failed password for root from" in s for s in lines) == 3
assert sum("Failed password for invalid user admin from" in s for s in lines) == 3
assert sum(s.endswith("Invalid user admin from 192.0.2.250") for s in lines) == 3
assert cowrie.to_lines(events, since=cowrie.parse_ts("2026-12-05T14:09:00Z"))[0].startswith("Jan  7 18:00:00")
print(f"conversion: {len(lines)} lines OK, e.g. {lines[-3]}")
if OFFLINE:
    print("OK (offline)")
    sys.exit(0)

import pandas as pd  # noqa: E402

from hack import data  # noqa: E402
from soc import simulate  # noqa: E402
from soc.agents import pipeline, sources  # noqa: E402

c = data.client()
assert simulate.loaded(c) == 0, "simulated lines already loaded: run `python -m soc.cowrie --reset` first"
try:
    # never mixed with a simulated scenario (compromise uses the same /24): one simulated line is enough to refuse
    c.insert("ssh_raw", [[simulate.SIM_LINE_NO, "Jan  7 18:00:00 SIMLAB sshd[1]: Failed password for root from "
                          "192.0.2.9 port 1 ssh2"]], column_names=["line_no", "line"])
    try:
        cowrie.guard(c)
        raise AssertionError("guard accepted simulated lines")
    except SystemExit as e:
        print("guard refuses:", e)
    c.command(f"ALTER TABLE ssh_raw DELETE WHERE line_no >= {simulate.SIM_LINE_NO} SETTINGS mutations_sync = 2")
    cowrie.guard(c)
    cowrie.feed(c, lines)
    kinds = dict(c.query("SELECT kind, sum(attempts) FROM ssh_events WHERE line_no >= %(l)s GROUP BY kind",
                         parameters={"l": cowrie.COWRIE_LINE_NO}).result_rows)
    print("parsed kinds:", kinds)
    assert kinds == {"failed_password": 3, "failed_invalid_user": 3, "invalid_user": 3, "accepted": 1,
                     "disconnect": 3}, kinds  # the PAM session line has no address: not kept
    nets = c.query("SELECT DISTINCT network FROM ssh_events WHERE line_no >= %(l)s",
                   parameters={"l": cowrie.COWRIE_LINE_NO}).result_rows
    assert nets == [(cowrie.NETWORK,)], nets
    origin = pd.Timestamp(simulate.risk_row(c, cowrie.NETWORK)["origin"])
    assert origin == pd.Timestamp(cowrie.START), origin  # the live hour is the Cowrie hour
    src = sources.ClickHouse()
    src.ticks()
    signal = src.signals(origin, pipeline.p1_min_failed()).get(cowrie.NETWORK)
    assert signal and signal["accepted_logins"] == 1 and signal["failed_24h"] == 6, signal
    base = {c_["net"]: c_ for c_ in src.candidates(origin)}.get(cowrie.NETWORK) or {
        "net": cowrie.NETWORK, "level": "ok", "forecast": None, "threshold": None, "actual_6h": None,
        "last_6h": signal["failed_24h"]}
    inc = pipeline.run_incident(src, {**base, "priority": "P1", "login_at": signal["login_at"]}, origin,
                                "check-cowrie")
    print(f"P1 {cowrie.NETWORK}: {signal} -> proposed {inc['proposed']} -> {inc['action']}")
    assert inc["priority"] == "P1" and inc["action"] != "block", inc["action"]  # accepted login: never block
finally:
    ok = cowrie.reset(c)  # own range only, then the clean counts of the real log
assert ok and simulate.loaded(c) == 0
print("OK")
