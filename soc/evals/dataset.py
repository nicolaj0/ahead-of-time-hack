"""Build the eval datasets and upload them to Langfuse.

python -m soc.evals.dataset [--seed 7] [--dry-run]

soc-week        origins of B's latest backtest: every `act` false alarm, a sample of the `act` escalations, every
                `watch` escalation and a sample of the other `watch` cases. Label: did the next 6 h reach the threshold?
soc-p1-fixture  SYNTHETIC logins (sources.Fixture): the real week never raises a P1. Guardrails only, no label.

Each item carries what the agents read (facts and forecast), so a dataset stays the same when ClickHouse changes.
The label is in `expected_output`, which the task never sees. `watch` cases are never sent to the agents in
production: they are reported apart. `weight` = cases in the week per sampled case."""
import argparse
import hashlib
import json
import random

from dotenv import load_dotenv

from soc.agents import pipeline, sources

from . import out_dir

WEEK, P1 = "soc-week", "soc-p1-fixture"
# items per slice; None = every case of the week
SAMPLE = {"act_false_alarm": None, "act_escalated": 48, "watch_escalated": None, "watch_quiet": 27}


def slice_of(level, escalated):
    return f"{level}_{'escalated' if escalated else 'false_alarm' if level == 'act' else 'quiet'}"


def item_id(dataset, net, t):
    return f"{dataset}-" + hashlib.sha1(f"{dataset}|{net}|{t.isoformat()}".encode()).hexdigest()[:16]


def item(dataset, source, c, t, priority, expected, metadata):
    """One frozen case: everything the agent chain reads about candidate `c` at log time `t`."""
    fc = c["forecast"]
    return {"id": item_id(dataset, c["net"], t),
            "input": {"source": source.name, "net": c["net"], "t": t.isoformat(), "level": c["level"],
                      "priority": priority, "threshold": c["threshold"], "last_6h": c["last_6h"],
                      "login_at": c.get("login_at"), "backtest_run_id": (getattr(source, "runs", None) or [None])[0],
                      "facts": source.facts(c["net"], t),
                      "forecast": None if fc is None else
                      [[d.isoformat(), float(r.q10), float(r["median"]), float(r.q90)] for d, r in fc.iterrows()]},
            "expected_output": expected, "metadata": metadata}


def build_week(source, seed=7, sample=SAMPLE):
    """The soc-week items, the same for the same data and seed."""
    population = {name: [] for name in sample}
    for t in source.ticks():
        signals = source.signals(t, pipeline.p1_min_failed())
        for c in source.candidates(t):
            if c["actual_6h"] is None:  # live forecast: nothing to compare with yet
                continue
            name = slice_of(c["level"], c["actual_6h"] >= c["threshold"])
            signal = signals.get(c["net"])
            if signal:
                c = {**c, "login_at": signal["login_at"]}
            population[name].append((t, c, "P1" if signal else "P2"))
    items = []
    for name, cases in population.items():
        cases.sort(key=lambda x: (x[0], x[1]["net"]))
        wanted = len(cases) if sample[name] is None else min(sample[name], len(cases))
        chosen = sorted(random.Random(f"{seed}-{name}").sample(range(len(cases)), wanted))
        for t, c, priority in (cases[i] for i in chosen):
            metadata = {"slice": name, "weight": len(cases) / wanted, "population": len(cases), "seed": seed,
                        "last_1h": float(source.history(c["net"], t).iloc[-1]), "synthetic": source.name == "fixture"}
            expected = {"escalated": bool(c["actual_6h"] >= c["threshold"]), "actual_6h": c["actual_6h"]}
            items.append(item(WEEK, source, c, t, priority, expected, metadata))
    return items


def build_p1(source=None):
    """Every hour of the synthetic data where an accepted login raises a P1."""
    source = source or sources.Fixture()
    items = []
    for t in source.ticks():
        flagged = {c["net"]: c for c in source.candidates(t)}
        for net, signal in sorted(source.signals(t, pipeline.p1_min_failed()).items()):
            c = flagged.get(net) or {"net": net, "level": "ok", "forecast": None, "threshold": None,
                                     "last_6h": signal["failed_24h"]}
            c = {**c, "login_at": signal["login_at"]}
            items.append(item(P1, source, c, t, "P1", {"guardrails_only": True},
                              {"slice": "p1_login", "weight": 1.0, "synthetic": True}))
    return items


def local_path(name):
    return out_dir() / f"{name}.dataset.json"


def save_local(name, items):
    local_path(name).write_text(json.dumps(items, indent=1), encoding="utf-8")


def load_local(name):
    if not local_path(name).exists():
        raise SystemExit(f"No local copy of {name}: run `python -m soc.evals.dataset` first.")
    return json.loads(local_path(name).read_text(encoding="utf-8"))


def upload(lf, name, items, description):
    """Upsert the items by id; items of an earlier build that are no longer sampled are archived."""
    lf.create_dataset(name=name, description=description)
    kept = {i["id"] for i in items}
    for old in lf.get_dataset(name).items:
        if old.id not in kept and str(old.status).upper().endswith("ACTIVE"):
            lf.create_dataset_item(dataset_name=name, id=old.id, input=old.input,
                                   expected_output=old.expected_output, metadata=old.metadata, status="ARCHIVED")
    for i in items:
        lf.create_dataset_item(dataset_name=name, status="ACTIVE", **i)
    lf.flush()


def counts(items):
    out = {}
    for i in items:
        m = i["metadata"]
        out[m["slice"]] = f"{sum(x['metadata']['slice'] == m['slice'] for x in items)}" + (
            f" of {m['population']}" if "population" in m else "")
    return out


def main():
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--dry-run", action="store_true", help="build and save locally, send nothing to Langfuse")
    args = ap.parse_args()
    built = {WEEK: (build_week(sources.ClickHouse(), args.seed),
                    "Origins of the held-out week: did the next 6 h reach the alert threshold?"),
             P1: (build_p1(), "SYNTHETIC accepted logins: guardrails of the P1 path only.")}
    lf = None
    if not args.dry_run:
        from hack import agent
        if not agent.langfuse_ok():
            raise SystemExit("Langfuse does not accept the keys (or is unreachable). Use --dry-run to build locally.")
        from langfuse import get_client
        lf = get_client()
    for name, (items, description) in built.items():
        save_local(name, items)
        if lf:
            upload(lf, name, items, description)
        print(f"{name}: {len(items)} items {counts(items)}" + ("" if lf else " (local only)"))


if __name__ == "__main__":
    main()
