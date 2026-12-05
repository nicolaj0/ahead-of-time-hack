"""Run the agent chain over an eval dataset and score it: one Langfuse dataset run per repeat.

python -m soc.evals.run --name baseline [--repeats 3] [--max-tokens 4000000] [--dataset soc-week]
python -m soc.evals.run --name wiring --mock --repeats 1      wiring only: no Mistral, the figures mean nothing
python -m soc.evals.run --name local --mock --offline         local copy of the dataset, nothing sent anywhere

Same chain as the harness (pipeline.run_incident), with an empty case file so items do not influence each other and
the disk cache off so every repeat is a fresh answer. A failed analysis is scored as wrong, not dropped."""
import argparse
import asyncio
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import time

import pandas as pd
from dotenv import load_dotenv

from hack import agent
from soc import observability
from soc.agents import pipeline

from . import ROOT, dataset, judge, metrics, out_dir, scores


class Frozen:
    """The data source of one eval item: what was stored in it, nothing else."""

    def __init__(self, item_input):
        self.name, self._input = item_input["source"], item_input

    def facts(self, net, t):
        assert (net, t.isoformat()) == (self._input["net"], self._input["t"])
        return json.loads(json.dumps(self._input["facts"]))


def candidate(item_input):
    points = item_input["forecast"]
    forecast = None if points is None else pd.DataFrame(
        [p[1:] for p in points], columns=["q10", "median", "q90"], index=pd.DatetimeIndex([p[0] for p in points]))
    return {**{k: item_input[k] for k in ("net", "level", "priority", "threshold", "last_6h", "login_at")},
            "forecast": forecast}


def transient(error):
    """The API's quota or a server-side error: it says nothing about the agents."""
    text = f"{type(error).__name__} {error}".lower()
    return bool(re.search(r"status:? (?:429|5\d\d)\b", text)) or "rate limit" in text or "rate_limit_exceeded" in text


def retrying(fn, wait=20, attempts=4):
    """fn(), tried again after a transient API error."""
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as e:
            if attempt == attempts or not transient(e):
                raise
            time.sleep(wait * attempt)


def execute(item_input, run_id, max_tokens, retry_wait=20):
    """The eval task for one item. Never raises: Langfuse would drop the item from the run."""
    if observability.TOKENS >= max_tokens:
        return {"skipped": True}
    steps = {}
    try:
        ticket = retrying(lambda: pipeline.run_incident(
            Frozen(item_input), candidate(item_input), pd.Timestamp(item_input["t"]), run_id,
            on_step=lambda name, _, out: steps.__setitem__(name, out), case_file=()), retry_wait)
    except Exception as e:
        return {"error": f"{type(e).__name__}: {str(e)[:300]}"}
    keep = ("action", "proposed", "reasons", "confidence", "invalid_answer", "critic_note", "guardrails",
            "downgraded", "headline", "risk", "alert", "checks", "facts", "usage", "mocked")
    return {**{k: ticket[k] for k in keep}, "forecast": steps.get("forecast")}


def score_item(item_input, output, expected, judged):
    """[(name, value, comment)]: the code checks, then the judge."""
    found = scores.item_scores(item_input, output, expected)
    if judged and "action" in output:
        try:
            verdict = retrying(lambda: judge.judge(item_input, output))
            found += [(name, v, note) for name, (v, note) in verdict.items()]
        except Exception as e:
            found.append(("judge_failed", 1, f"{type(e).__name__}: {str(e)[:200]}"))
    return found


def _row(item_id, item_input, expected, metadata, output, found):
    return {"id": item_id, "input": item_input, "expected": expected, "metadata": metadata, "output": output,
            "scores": {name: value for name, value, _ in found}}


def offline_pass(items, run_name, max_tokens, judged):
    rows = []
    for i in items:
        output = execute(i["input"], run_name, max_tokens)
        found = score_item(i["input"], output, i["expected_output"], judged)
        rows.append(_row(i["id"], i["input"], i["expected_output"], i["metadata"], output, found))
    return rows, None


def langfuse_pass(lf, items, name, run_name, max_tokens, judged, concurrency, metadata):
    from langfuse import Evaluation

    async def task(*, item, **_):
        return await asyncio.to_thread(execute, item.input, run_name, max_tokens)

    async def evaluator(*, input, output, expected_output, **_):
        found = await asyncio.to_thread(score_item, input, output, expected_output, judged)
        return [Evaluation(name=n, value=v, comment=c or None, data_type="BOOLEAN") for n, v, c in found]

    def rows_of(item_results):
        return [_row(r.item.id, r.item.input, r.item.expected_output, r.item.metadata, r.output,
                     [(e.name, e.value, e.comment) for e in r.evaluations]) for r in item_results]

    def run_evaluator(*, item_results, **_):
        return [Evaluation(name=n, value=float(v), comment=c, data_type="NUMERIC")
                for n, v, c in metrics.flat(metrics.of_pass(rows_of(item_results)))]

    result = lf.run_experiment(name=name, run_name=run_name, data=items, task=task, evaluators=[evaluator],
                               run_evaluators=[run_evaluator], max_concurrency=concurrency, metadata=metadata)
    lost = len(items) - len(result.item_results)
    if lost:
        print(f"WARNING: Langfuse dropped {lost} items from {run_name}: its figures are incomplete.")
    return rows_of(result.item_results), result.experiment_url


def git_commit():
    def git(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    return git("rev-parse", "--short", "HEAD") + ("-dirty" if git("status", "--porcelain", "-uno") else "")


def run_metadata(name, items, mock):
    prompts = pipeline.ORCHESTRATOR + pipeline.CRITIC + pipeline.DRAFTER
    seeds = sorted({str(i["metadata"].get("seed", "-")) for i in items})
    return {"dataset": name, "dataset_seed": ",".join(seeds), "git_commit": git_commit(),
            "requested_model": "mock" if mock else os.getenv("MISTRAL_MODEL", "mistral-large-latest"),
            "reasoning_effort": os.getenv("MISTRAL_REASONING_EFFORT") or "default",
            "prompts": hashlib.sha256(prompts.encode()).hexdigest()[:12]}


def _share(v):
    return "-" if v is None else f"{v['value']:.1%} {v['ci95']}" if "value" in v else f"{v['k']} of {v['n']} {v['ci95']}"


def report(summary):
    """The summary as printed."""
    lines = [f"{summary['name']}: dataset {summary['dataset']}, {len(summary['passes'])} repeat(s), "
             f"{summary['tokens']:,} tokens"]
    if summary["mock"]:
        lines.append("MOCK agents: this checks the wiring, the figures say nothing about the models.")
    for p in summary["passes"]:
        m = p["metrics"]
        lines.append(f"\n{p['run_name']}: {m['items']} items, {m['failed']} failed, {m['skipped']} skipped"
                     + (f"  {p['url']}" if p["url"] else ""))
        for level, block in m["levels"].items():
            lines.append(f"  level {level}" + ("  (production never sends these to the agents)" if level == "watch"
                                               else ""))
            for who, f in [("agents", block["agents"])] + list(block["baselines"].items()):
                lines.append(f"    {who:12} precision {_share(f['precision'])} | recall {_share(f['recall'])} | "
                             f"false-alarm rate {_share(f['false_alarm_rate'])}")
                lines.append(f"    {'':12} false alarms lowered to monitor {_share(f['false_alarms_lowered'])} | "
                             f"real escalations lowered {_share(f['escalations_lowered'])}")
        for row in p["rows"]:
            if "allowed" in (row["expected"] or {}) and not row["output"].get("skipped"):
                o = row["output"]
                said = o["error"] if "error" in o else f"proposed {o['proposed']} -> {o['action']}"
                lines.append(f"  {row['metadata']['scenario']:12} {row['input']['priority']} {said}"
                             + ("  (benign)" if row["expected"]["benign"] else "")
                             + ("" if row["scores"]["action_allowed"] else "  NOT ALLOWED"))
        for name, v in m["checks"].items():
            if name.startswith("judge_") and not summary["judge_validated"]:
                continue
            lines.append(f"  {name}: {v['k']} of {v['n']} {v['ci95']}")
        if m.get("tokens_per_item") is not None:
            lines.append(f"  per item: {m['tokens_per_item']:,} tokens, cost USD {m['cost_usd_per_item']}")
    if summary["stability"]:
        lines.append(f"\nAction changed between repeats: {_share(summary['stability'])} items")
    if summary["judged"] and not summary["judge_validated"]:
        lines.append("Judge scores withheld: no passing `python -m soc.evals.judge --check` for this judge. "
                     "They are in Langfuse and in the summary file.")
    if any(p["metrics"]["skipped"] for p in summary["passes"]) or summary["repeats_left"]:
        lines.append(f"STOPPED at the token limit: {sum(p['metrics']['skipped'] for p in summary['passes'])} items "
                     f"skipped, {summary['repeats_left']} repeat(s) not started.")
    return "\n".join(lines)


def experiment(name, dataset_name, repeats=3, max_tokens=4_000_000, offline=False, concurrency=3, judged=True,
               limit=None):
    mock = agent.mocked()
    judged = judged and not mock
    path = out_dir() / f"{name}.json"
    if path.exists():
        raise SystemExit(f"{path} exists: pick another --name, so runs are never merged.")
    lf = None
    if offline:
        items = dataset.load_local(dataset_name)
    else:
        if not agent.langfuse_ok():
            raise SystemExit("Langfuse does not accept the keys (or is unreachable). Use --offline to run locally.")
        from langfuse import get_client
        lf = get_client()
        items = sorted((i for i in lf.get_dataset(dataset_name).items if str(i.status).upper().endswith("ACTIVE")),
                       key=lambda i: i.id)
    items = items[:limit]
    if not items:
        raise SystemExit(f"Dataset {dataset_name} is empty.")
    metadata = run_metadata(dataset_name, items if offline else [{"metadata": i.metadata} for i in items], mock)
    passes, left = [], 0
    for r in range(1, repeats + 1):
        if observability.TOKENS >= max_tokens:
            left = repeats - r + 1
            break
        run_name = f"{name}-r{r}"
        if offline:
            rows, url = offline_pass(items, run_name, max_tokens, judged)
        else:
            rows, url = langfuse_pass(lf, items, name, run_name, max_tokens, judged, concurrency, metadata)
        passes.append({"run_name": run_name, "url": url, "metrics": metrics.of_pass(rows), "rows": rows})
        summary = {"name": name, "dataset": dataset_name, "created": dt.datetime.now(dt.timezone.utc).isoformat(),
                   "mock": mock, "metadata": metadata, "tokens": observability.TOKENS, "judged": judged,
                   "judge_validated": bool(judged and (judge.validated() or {}).get("passed")),
                   "stability": metrics.stability([p["rows"] for p in passes]), "repeats_left": repeats - r,
                   "passes": passes}
        path.write_text(json.dumps(summary, indent=1), encoding="utf-8")  # kept even if a later repeat dies
    summary["repeats_left"] = left
    path.write_text(json.dumps(summary, indent=1), encoding="utf-8")
    if lf:
        lf.flush()
    return summary, path


def main():
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--name", required=True)
    ap.add_argument("--dataset", default=dataset.WEEK)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--max-tokens", type=int, default=4_000_000, help="Mistral tokens for the whole experiment")
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--limit", type=int, help="only the first N items (by id)")
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--mock", action="store_true", help="mock agents: tests the wiring only")
    ap.add_argument("--offline", action="store_true", help="local dataset copy, tracing off")
    args = ap.parse_args()
    os.environ["SOC_CACHE"] = "0"  # a repeat answered from the cache is not a repeat
    if args.mock:
        os.environ["MISTRAL_MOCK"] = "1"
    elif agent.mocked():
        raise SystemExit("No Mistral key (or MISTRAL_MOCK=1): an eval of the mock rule is not an eval. "
                         "Pass --mock to test the wiring.")
    if args.offline:
        os.environ["LANGFUSE_TRACING_ENABLED"] = "false"
    summary, path = experiment(args.name, args.dataset, args.repeats, args.max_tokens, args.offline, args.concurrency,
                               not args.no_judge, args.limit)
    print(report(summary))
    print(f"\nSummary: {path}")


if __name__ == "__main__":
    main()
