"""Figures over one pass of a dataset, for the agents and for code-only baselines on the same items.

A row is {"id", "input", "expected", "metadata", "output", "scores": {name: value}}. "Acting" is rate_limit or block.
Rates are reweighted to the week with the item weights; their 95% interval comes from resampling whole networks,
because consecutive hours of one network are not independent. Counts ("k of n") get a Wilson interval, which
ignores that dependence and is therefore on the narrow side."""
import math
import random


def wilson(k, n, z=1.96):
    if not n:
        return None
    p, d = k / n, 1 + z * z / n
    centre, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [round(max(0.0, (centre - half) / d), 3), round(min(1.0, (centre + half) / d), 3)]


def agent_acts(row):
    """What the chain decided. A failed analysis is wrong either way: acting on a false alarm, silent on an attack."""
    if "error" in row["output"]:
        return not row["expected"]["escalated"]
    return row["output"]["action"] != "monitor"


def _mock_rule(row):
    """pipeline's mock orchestrator picks block or rate_limit: it never monitors."""
    return True


BASELINES = {"always_act": lambda row: True,
             "mock_rule": _mock_rule,
             "persistence": lambda row: 6 * row["metadata"]["last_1h"] >= row["input"]["threshold"]}


def _ratios(rows, acts):
    w = {(a, e): 0.0 for a in (True, False) for e in (True, False)}
    for row in rows:
        w[(bool(acts(row)), bool(row["expected"]["escalated"]))] += row["metadata"]["weight"]
    def div(a, b):
        return a / b if b else None
    return {"precision": div(w[True, True], w[True, True] + w[True, False]),
            "recall": div(w[True, True], w[True, True] + w[False, True]),
            "false_alarm_rate": div(w[True, False], w[True, False] + w[False, False])}


def _bootstrap(rows, acts, samples=1000, seed=1):
    nets = {}
    for row in rows:
        nets.setdefault(row["input"]["net"], []).append(row)
    groups, rng = [nets[n] for n in sorted(nets)], random.Random(seed)
    seen = {}
    for _ in range(samples):
        drawn = [row for _ in groups for row in rng.choice(groups)]
        for name, value in _ratios(drawn, acts).items():
            if value is not None:
                seen.setdefault(name, []).append(value)
    return {name: [round(sorted(v)[int(0.025 * len(v))], 3), round(sorted(v)[int(0.975 * (len(v) - 1))], 3)]
            for name, v in seen.items()}


def evaluate(rows, acts):
    """Rates and counts for the decision rule `acts` on labelled rows."""
    if not rows:
        return None
    intervals = _bootstrap(rows, acts)
    out = {name: None if value is None else {"value": round(value, 3), "ci95": intervals.get(name)}
           for name, value in _ratios(rows, acts).items()}
    negatives = [r for r in rows if not r["expected"]["escalated"]]
    positives = [r for r in rows if r["expected"]["escalated"]]
    # on `act` cases these are the question: does the chain drop false alarms, and at what price in real attacks?
    for name, group in (("false_alarms_lowered", negatives), ("escalations_lowered", positives)):
        k = sum(not acts(r) for r in group)
        out[name] = {"k": k, "n": len(group), "ci95": wilson(k, len(group)),
                     "networks": len({r["input"]["net"] for r in group})}
    return out


def labelled(rows, level):
    return [r for r in rows if "escalated" in (r["expected"] or {}) and not r["output"].get("skipped")
            and r["input"]["level"] == level]


def of_pass(rows):
    """Everything about one pass over a dataset."""
    ran = [r for r in rows if not r["output"].get("skipped")]
    out = {"items": len(ran), "skipped": len(rows) - len(ran),
           "failed": sum("error" in r["output"] for r in ran), "levels": {}, "checks": {}}
    for level in ("act", "watch"):
        group = labelled(rows, level)
        if group:
            out["levels"][level] = {"agents": evaluate(group, agent_acts),
                                    "baselines": {n: evaluate(group, f) for n, f in BASELINES.items()}}
    names = sorted({n for r in ran for n in r["scores"]})
    for name in names:
        values = [r["scores"][name] for r in ran if name in r["scores"]]
        k = int(sum(values))
        out["checks"][name] = {"k": k, "n": len(values), "ci95": wilson(k, len(values))}
    usage = [r["output"]["usage"] for r in ran if "usage" in r["output"]]
    if usage:
        costs = [u["cost_usd"] for u in usage if u["cost_usd"] is not None]
        out["tokens_per_item"] = round(sum(u["input_tokens"] + u["output_tokens"] for u in usage) / len(usage))
        out["cost_usd_per_item"] = round(sum(costs) / len(costs), 6) if costs else None
        out["models"] = sorted({m for u in usage for m in u.get("models", [])})
    return out


def stability(passes):
    """Share of items whose action changed between repeats (items answered at least twice)."""
    actions = {}
    for rows in passes:
        for r in rows:
            if "action" in r["output"]:
                actions.setdefault(r["id"], []).append(r["output"]["action"])
    repeated = [a for a in actions.values() if len(a) > 1]
    if not repeated:
        return None
    k = sum(len(set(a)) > 1 for a in repeated)
    return {"k": k, "n": len(repeated), "ci95": wilson(k, len(repeated))}


def flat(summary):
    """(name, value, comment) for the run-level scores in Langfuse."""
    out = []
    if summary["items"]:
        out.append(("completed_rate", 1 - summary["failed"] / summary["items"], f"{summary['failed']} failed"))
    for level, block in summary["levels"].items():
        for who, figures in [("", block["agents"])] + [(f"baseline_{n}_", f) for n, f in block["baselines"].items()]:
            for name, v in figures.items():
                if v is None:
                    continue
                if "value" in v:
                    out.append((f"{level}_{who}{name}", v["value"], f"95% {v['ci95']}, reweighted to the week"))
                elif v["n"]:
                    out.append((f"{level}_{who}{name}", v["k"] / v["n"],
                                f"{v['k']} of {v['n']}, 95% {v['ci95']}, {v['networks']} networks"))
    return out
