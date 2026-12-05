"""Each simulated scenario against the agents, on a LOCAL ClickHouse with the real log loaded: inject, read the
network's `ssh_risk` row, run the mock agents on the live hour as the harness triages it (P1 first, then `act`),
check the expected outcome, reset. Mock agents, tracing off: no tokens.

  CLICKHOUSE_HOST=localhost CLICKHOUSE_PORT=18123 CLICKHOUSE_SECURE=0 CLICKHOUSE_PASSWORD=... \
  python checks/test_scenarios.py [scenario ...]

Refuses any other host: it writes ssh_raw and the derived tables. Always ends with the database reset."""
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if os.getenv("CLICKHOUSE_HOST") not in ("localhost", "127.0.0.1"):
    sys.exit("Local ClickHouse only: set CLICKHOUSE_HOST=localhost (and PORT, SECURE=0, PASSWORD).")
os.environ.update(MISTRAL_MOCK="1", LANGFUSE_TRACING_ENABLED="false", LANGFUSE_PUBLIC_KEY="", LANGFUSE_SECRET_KEY="")
os.environ.pop("SOC_FIXTURE", None)

import pandas as pd  # noqa: E402

from hack import data  # noqa: E402
from soc import simulate  # noqa: E402
from soc.agents import pipeline, sources  # noqa: E402


def agents_on(network, origin):
    """The harness's triage at the live origin, for this network only, then the agents (mock). None if not flagged."""
    src, t = sources.ClickHouse(), pd.Timestamp(origin)
    src.ticks()
    flagged = {c["net"]: c for c in src.candidates(t)}
    signal = src.signals(t, pipeline.p1_min_failed()).get(network)
    if signal:
        base = flagged.get(network) or {"net": network, "level": "ok", "forecast": None, "threshold": None,
                                        "actual_6h": None, "last_6h": signal["failed_24h"]}
        c = {**base, "priority": "P1", "login_at": signal["login_at"]}
    elif network in flagged and flagged[network]["level"] == "act":
        c = {**flagged[network], "priority": "P2"}
    else:
        return None
    return pipeline.run_incident(src, c, t, "check-scenarios")


# scenario -> (levels accepted, expected incident: None = no incident, else (priority, proposed, final action))
EXPECT = {
    "escalation": ({"act"}, ("P2", "block", "block")),
    "burst": ({"ok"}, None),
    "distributed": ({"ok", "watch"}, None),
    "backup_job": ({"act"}, ("P1", "block", "rate_limit")),  # false positive: block refused by the guardrail
    "fading": ({"act"}, ("P2", "rate_limit", "rate_limit")),  # declining: no block, unlike escalation
    "compromise": ({"ok", "watch"}, ("P1", None, "rate_limit")),  # below act, still P1, never left at monitor
}

c = data.client()
assert simulate.loaded(c) == 0, "simulated lines already loaded: run `python -m soc.simulate --reset` first"
names = sys.argv[1:] or list(EXPECT)
try:
    for name in names:
        r = simulate.run_scenario(name, c=c)
        row, (levels, expect) = r["risk"], EXPECT[name]
        inc = agents_on(r["network"], r["origin"])
        got = None if inc is None else (inc["priority"], inc["proposed"], inc["action"])
        print(f"{name:12} {r['network']:16} level {row['level']:5} median {row['next_6h_median']:7.1f} "
              f"q90 {row['next_6h_q90']:7.1f} logins {r['logins']} -> "
              + ("no incident" if inc is None else
                 f"{inc['priority']} proposed {inc['proposed']} -> {inc['action']}"
                 + (f" (downgraded; {' '.join(inc['guardrails'])})" if inc["downgraded"] else "")))
        assert row["level"] in levels, (name, row["level"])
        if expect is None:
            assert inc is None, (name, got)
        else:
            assert inc is not None, name
            assert all(e is None or e == g for e, g in zip(expect, got)), (name, expect, got)
        assert simulate.reset_scenarios(c)["ok"], name
finally:
    if simulate.loaded(c):
        print("cleanup reset:", simulate.reset_scenarios(c)["ok"])
    assert simulate.loaded(c) == 0
print("OK")
