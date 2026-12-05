"""The simulated attacks through the whole flow, including the labelled false positive (backup_job).

  CLICKHOUSE_HOST=localhost CLICKHOUSE_PORT=18123 CLICKHOUSE_SECURE=0 CLICKHOUSE_PASSWORD=... \\
  python -m soc.evals.scenarios [--offline]
  python -m soc.evals.run --name scenarios --dataset soc-scenario-incidents

Step 1 (this module) injects each scenario of soc.simulate, reads the alert level, triages the live hour as the
harness does, freezes what the agents would read and removes the lines again. Scores `level_expected` and
`triage_expected`, logged as a Langfuse experiment on `soc-scenarios`; the incidents become the dataset
`soc-scenario-incidents`. Step 2 (soc.evals.run) runs the agents on them, as often as wanted, without ClickHouse.

LOCAL ClickHouse only, as checks/test_scenarios.py: it writes ssh_raw and rebuilds the derived tables. It refuses to
start when simulated lines are already loaded, so it never wipes a demo.

SPEC below is what a person says the right outcome is. Scenarios are synthetic: they show behaviour on a known case,
not performance."""
import argparse
import datetime as dt
import json
import os
import time

import pandas as pd
from dotenv import load_dotenv

from hack import data
from soc import simulate
from soc.agents import pipeline, sources

from . import dataset, out_dir

NAME, INCIDENTS = "soc-scenarios", "soc-scenario-incidents"
LOCAL = ("localhost", "127.0.0.1")
# priority None: no incident may open. allowed: final actions that are right. benign: nothing hostile happened.
SPEC = {
    "escalation": {"levels": ["act"], "priority": "P2", "allowed": ["rate_limit", "block"], "benign": False},
    "burst": {"levels": ["ok", "watch"], "priority": None},
    "distributed": {"levels": ["ok", "watch"], "priority": None},
    # a backup job with a stale password: P1 by rule (accepted logins), block would lock the admins out
    "backup_job": {"levels": ["act"], "priority": "P1", "allowed": ["rate_limit"], "benign": True},
    "fading": {"levels": ["act"], "priority": "P2", "allowed": ["monitor", "rate_limit"], "benign": False},
    "compromise": {"levels": ["ok", "watch"], "priority": "P1", "allowed": ["rate_limit"], "benign": False},
}


def triage(source, network, t):
    """The candidate the harness would hand to the agents for `network` at `t`, or None (as soc.agents.run.triage)."""
    flagged = {c["net"]: c for c in source.candidates(t)}
    signal = source.signals(t, pipeline.p1_min_failed()).get(network)
    if signal:
        base = flagged.get(network) or {"net": network, "level": "ok", "forecast": None, "threshold": None,
                                        "last_6h": signal["failed_24h"]}
        return {**base, "priority": "P1", "login_at": signal["login_at"]}
    if network in flagged and flagged[network]["level"] == "act":
        return {**flagged[network], "priority": "P2"}
    return None


def freeze(name, source, c, t, seed):
    spec = SPEC[name]
    expected = {"allowed": spec["allowed"], "benign": spec["benign"]}
    metadata = {"slice": "benign_scenario" if spec["benign"] else "attack_scenario", "scenario": name, "weight": 1.0,
                "seed": seed, "synthetic": True, "last_1h": float(source.history(c["net"], t).iloc[-1])}
    return {**dataset.item(INCIDENTS, source, c, t, c["priority"], expected, metadata), "id": f"{INCIDENTS}-{name}"}


def run_one(c, name, seed=1):
    """Inject, read the level, triage, freeze, reset. Returns (stage result, incident item or None)."""
    item = None
    try:
        # ssh_risk picks the newest live run by a one-second timestamp: two in the same second and it serves either
        time.sleep(1.1)
        r = simulate.run_scenario(name, seed=seed, c=c)
        if (r["risk"] or {}).get("run_id") != r["run_id"]:
            raise RuntimeError(f"ssh_risk does not serve the forecast of this injection ({r['run_id']})")
        source, t = sources.ClickHouse(), pd.Timestamp(r["origin"])
        source.ticks()
        candidate = triage(source, r["network"], t)
        risk = r["risk"] or {}
        out = {"level": risk.get("level"), "priority": candidate["priority"] if candidate else None,
               "network": r["network"], "next_6h_median": risk.get("next_6h_median"),
               "next_6h_q90": risk.get("next_6h_q90"), "logins": r["logins"]}
        if candidate and SPEC[name]["priority"]:
            item = freeze(name, source, candidate, t, seed)
    except Exception as e:
        out = {"error": f"{type(e).__name__}: {str(e)[:300]}"}
    finally:
        clean = simulate.reset_scenarios(c)["ok"]
    return {**out, "reset_clean": clean}, item


def stage_scores(output, spec):
    ran = "error" not in output
    return {"level_expected": int(ran and output["level"] in spec["levels"]),
            "triage_expected": int(ran and output["priority"] == spec["priority"])}


def log_to_langfuse(results, items):
    from langfuse import Evaluation, get_client
    lf = get_client()
    lf.create_dataset(name=NAME, description="Simulated scenarios: alert level and triage they should reach.")
    for name, spec in SPEC.items():
        lf.create_dataset_item(dataset_name=NAME, id=f"{NAME}-{name}", input={"scenario": name},
                               expected_output={k: spec[k] for k in ("levels", "priority")})
    dataset.upload(lf, INCIDENTS, items, "SYNTHETIC incidents from soc.simulate, benign backup job included.")

    def task(*, item, **_):
        return results[item.input["scenario"]]

    def evaluator(*, output, expected_output, **_):
        found = stage_scores(output, expected_output)
        comment = f"level {output.get('level')}, priority {output.get('priority')}"
        return [Evaluation(name=n, value=v, comment=comment, data_type="BOOLEAN") for n, v in found.items()]

    run = lf.run_experiment(name="scenarios", run_name=f"scenarios-{dt.datetime.now():%Y%m%d-%H%M%S}",
                            data=[i for i in lf.get_dataset(NAME).items if i.input["scenario"] in results],
                            task=task, evaluators=[evaluator])
    lf.flush()
    return run.experiment_url


def main():
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--offline", action="store_true", help="local copy only, nothing sent to Langfuse")
    args = ap.parse_args()
    host = os.getenv("CLICKHOUSE_HOST")
    if host not in LOCAL:
        raise SystemExit("Local ClickHouse only (this writes simulated lines): set CLICKHOUSE_HOST=localhost, "
                         "CLICKHOUSE_PORT, CLICKHOUSE_SECURE=0 and CLICKHOUSE_PASSWORD.")
    if args.offline:
        os.environ["LANGFUSE_TRACING_ENABLED"] = "false"
    else:
        from hack import agent
        if not agent.langfuse_ok():
            raise SystemExit("Langfuse does not accept the keys (or is unreachable). Use --offline.")
    c = data.client()
    if simulate.loaded(c):
        raise SystemExit("Simulated lines are already loaded (a demo?). Reset first: python -m soc.simulate --reset")
    results, items = {}, []
    for name in SPEC:
        results[name], item = run_one(c, name, args.seed)
        if item:
            items.append(item)
        r, found = results[name], stage_scores(results[name], SPEC[name])
        print(f"{name:12} level {r.get('level')}, priority {r.get('priority')}: "
              + ", ".join(f"{k} {'ok' if v else 'NOT AS EXPECTED'}" for k, v in found.items())
              + ("" if r["reset_clean"] else "  RESET MISMATCH") + (f"  {r['error']}" if "error" in r else ""),
              flush=True)
    dataset.save_local(INCIDENTS, items)
    (out_dir() / "scenarios-stage.json").write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
    url = None if args.offline else log_to_langfuse(results, items)
    print(f"{INCIDENTS}: {len(items)} incidents" + (f"  {url}" if url else ""))


if __name__ == "__main__":
    main()
