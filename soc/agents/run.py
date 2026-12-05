"""The harness: walk through the forecast origins hour by hour and open an incident where it is warranted.

One pass:  python -m soc.agents.run --fixture --hours 3
Service:   python -m soc.agents.run --fixture --loop   (runs until stopped; see soc/serve.py)

Each hour, in code and for free: possible compromises (P1), networks at `act` (P2, the agents are called) and
networks at `watch` (listed, no agent). As a service it processes origins that newly arrived, else replays.
Agents (Mistral) only run within the token budget and while humans keep up; what is skipped is listed."""
import argparse
import os
import signal
import sys
import time
import uuid

import pandas as pd
from dotenv import load_dotenv

load_dotenv()
from langfuse import get_client  # noqa: E402

from hack import agent  # noqa: E402
from soc import observability  # noqa: E402
from soc.agents import pipeline, queue, sources  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("--fixture", action="store_true", help="synthetic data instead of ClickHouse")
p.add_argument("--loop", action="store_true", help="run until stopped")
p.add_argument("--from", dest="start", help="first origin to replay, e.g. '2018-01-03 03:00' (default: the first)")
p.add_argument("--hours", type=int, help="origins per pass (default: all)")
p.add_argument("--sleep", type=float, default=0, help="seconds between hours of log time")
p.add_argument("--max-incidents", type=int, default=5, help="one pass: incidents per run; service: waiting for a human")
p.add_argument("--token-budget", type=int, default=int(os.getenv("SOC_TOKEN_BUDGET") or 30000),
               help="Mistral tokens per 24 h, over all runs")
p.add_argument("--p1-reserve", type=float, default=float(os.getenv("SOC_P1_RESERVE") or 0.2),
               help="share of the token budget kept for possible compromises")
p.add_argument("--cooldown", type=int, default=6, help="hours before the same network can reopen an incident")
p.add_argument("--fresh-net", help="analyse this network again even if an earlier run already did (demo panel)")
p.add_argument("--force-net", help="open an incident for this network whatever its level (demo panel)")
p.add_argument("--run-id", help="set by the console to follow the run it started")
args = p.parse_args()
signal.signal(signal.SIGTERM, lambda *_: sys.exit("stopped"))  # exit cleanly, so pending traces are flushed

lock = queue.lock()  # held until this process ends
if lock is None:
    raise SystemExit("Another harness is already writing to this queue: stop it first (console, or soc.serve).")
source = sources.Fixture() if args.fixture else sources.ClickHouse()
run_id = args.run_id or f"replay-{uuid.uuid4().hex[:8]}"
mode = "MOCK" if agent.mocked() else "Mistral"
opened = failed = failures_in_a_row = scored = matched = 0
paused_until = 0.0
known_origins = None
analysed = {}  # network -> latest log hour analysed in this run: a replayed pass never reopens it
missed = {}  # (network, priority) -> what could not be analysed in this run, until it is
estimate = int(os.getenv("SOC_INCIDENT_TOKENS") or 10000)  # tokens set aside before an incident may start
URGENT = ("token budget reached", "agents paused after repeated failures", "agents failed")
NOT_ANALYSED = URGENT + ("waiting for human decisions", "incident cap reached")  # other reasons: already covered


def hold_reason(priority):
    """Why no new incident may be analysed right now, or None. P1 ignores the backlog and uses the reserve."""
    limit = args.token_budget if priority == "P1" else args.token_budget * (1 - args.p1_reserve)
    if queue.spent_today() + estimate > limit:  # a whole incident must still fit
        return "token budget reached"
    if time.time() < paused_until:
        return "agents paused after repeated failures"
    if priority == "P1":
        return None
    if args.loop and len(queue.pending()) >= args.max_incidents:
        return "waiting for human decisions"
    if not args.loop and opened >= args.max_incidents:
        return "incident cap reached"


def duplicate_reason(c, t):
    """Why this candidate is already covered, or None."""
    earlier = queue.incidents()
    if c["net"] in (args.fresh_net, args.force_net):  # injected again: what earlier runs saw was other data
        earlier = [i for i in earlier if i["run_id"] == run_id]
    waiting = {i["id"] for i in queue.pending()}
    if c["priority"] == "P1":  # each successful login is reported once; a newer one opens a new incident
        seen = any(i["net"] == c["net"] and i.get("login_at") == c["login_at"] for i in earlier)
        return "this login is already reported" if seen else None
    if any(i["net"] == c["net"] and i["t"] == t.isoformat() for i in earlier):
        return "this hour is already analysed"
    if any(i["net"] == c["net"] and i["id"] in waiting for i in earlier):
        return "already waiting for you"
    if c["net"] in analysed and t < analysed[c["net"]] + pd.Timedelta(hours=args.cooldown):
        return "analysed recently, or earlier in this run"


def score(trace_id, **values):
    """Boolean scores on one incident's trace."""
    if trace_id:
        for name, value in values.items():
            get_client().create_score(name=name, value=int(value), data_type="BOOLEAN", trace_id=trace_id)


def open_incident(c, t):
    """Run the agents on one candidate. Returns None on success, else the reason it was not analysed."""
    global opened, failed, failures_in_a_row, paused_until, estimate, scored, matched
    net, key = c["net"], f"{run_id}-{opened + failed + 1}"
    queue.emit("incident_started", id=key, net=net, t=t.isoformat(), priority=c["priority"])
    before = observability.TOKENS
    trace_id = get_client().create_trace_id(seed=f"{key}-{net}-{t.isoformat()}")  # known even if the chain fails
    truth = None if c["actual_6h"] is None else c["actual_6h"] >= c["threshold"]  # B's definition of at-risk
    try:
        inc = pipeline.run_incident(source, c, t, run_id, case_file=queue.case_file(net, t.isoformat()),
                                    on_step=lambda name, sec, out: queue.emit("step", id=key, agent=name, seconds=sec,
                                                                              output=out), langfuse_trace_id=trace_id)
    except Exception as e:  # one failed call must not stop the service
        failed, failures_in_a_row = failed + 1, failures_in_a_row + 1
        if failures_in_a_row >= 3:  # quota or outage: stop hammering the API
            paused_until, failures_in_a_row = time.time() + 600, 0
        message = f"agents failed ({type(e).__name__}: {str(e)[:150]})"
        score(trace_id, incident_completed=False)
        if truth is not None:  # a failure is a wrong answer, not one case fewer
            scored += 1
            score(trace_id, escalation_happened=truth, escalation_correct=False)
        queue.emit("error", id=key, message=message, trace_id=trace_id)
        print(f"  {t:%m-%d %H:00} {net}: {message}", flush=True)
        return "agents failed"
    finally:
        used = observability.TOKENS - before
        estimate = max(estimate, used)
        queue.add_spend(used)  # failed incidents spend tokens too
    opened, failures_in_a_row = opened + 1, 0
    score(inc["trace_id"], incident_completed=True)
    correct = None if truth is None else pipeline.matches_outcome(inc["action"], truth)  # live forecast: no eval yet
    if truth is not None:
        scored, matched = scored + 1, matched + int(correct)
        score(inc["trace_id"], escalation_happened=truth, escalation_correct=correct)
    fc = c["forecast"]
    inc.update(id=key, run_id=run_id, escalation_happened=truth, correct=correct, login_at=c.get("login_at"),
               history=[[d.isoformat(), float(v)] for d, v in source.history(net, t).items()],
               forecast=[] if fc is None else [[d.isoformat(), float(r.q10), float(r["median"]), float(r.q90)]
                                               for d, r in fc.iterrows()])
    queue.add(inc)
    queue.emit("incident", id=key, net=net, action=inc["action"], usage=inc["usage"], trace_id=inc["trace_id"])
    print(f"  {t:%m-%d %H:00} {c['priority']} {net}: {inc['action']} (proposed {inc['proposed']}), "
          f"{inc['usage']['llm_calls']} LLM calls, trace {inc['trace_id']}", flush=True)


def triage(t):
    """Rank by risk, code only: (candidates for the agents, networks to watch)."""
    flagged = {c["net"]: c for c in source.candidates(t)}
    signals = source.signals(t, pipeline.p1_min_failed())
    candidates = []
    for net, s in signals.items():  # P1: a login from a network without a forecast is still reported
        base = flagged.get(net) or {"net": net, "level": "ok", "forecast": None, "threshold": None, "actual_6h": None,
                                    "last_6h": s["failed_24h"]}
        candidates.append({**base, "priority": "P1", "login_at": s["login_at"]})
    act = [c for c in flagged.values() if c["level"] == "act" and c["net"] not in signals]
    candidates += [{**c, "priority": "P2"} for c in sorted(act, key=lambda c: -c["forecast"]["q90"].sum())]
    if args.force_net and all(c["net"] != args.force_net for c in candidates):
        asked = flagged.get(args.force_net) or source.candidate(t, args.force_net)
        flagged.pop(args.force_net, None)  # analysed, so not only listed to watch
        candidates.insert(0, {**asked, "priority": "P2"})
    watch = [{"net": c["net"], "next_6h_q90": round(float(c["forecast"]["q90"].sum())), "last_6h": c["last_6h"]}
             for c in flagged.values() if c["level"] == "watch" and c["net"] not in signals]
    return candidates, sorted(watch, key=lambda w: -w["next_6h_q90"])


def one_pass(ticks, number):
    caught = false_alarms = 0  # over every `act` flag of the pass, as B counts them
    for k, t in enumerate(ticks, 1):
        candidates, watch = triage(t)
        for c in candidates:
            if c["level"] == "act" and c["actual_6h"] is not None:
                caught, false_alarms = (caught + 1, false_alarms) if c["actual_6h"] >= c["threshold"] else (
                    caught, false_alarms + 1)
        queue.emit("tick", k=k, total=len(ticks), number=number, t=t.isoformat(),
                   flagged=[f"{c['priority']} {c['net']}" for c in candidates][:8], n_flagged=len(candidates),
                   n_watch=len(watch), watch=watch[:30], tokens=queue.spent_today(), budget=args.token_budget)
        now = []
        for c in candidates:
            reason = duplicate_reason(c, t) or hold_reason(c["priority"]) or open_incident(c, t)
            key = (c["net"], c["priority"])
            if reason:
                now.append(reason)
            else:
                analysed[c["net"]] = t
            if reason in NOT_ANALYSED:
                first = missed.get(key, {}).get("since", t.isoformat())
                missed[key] = {"net": c["net"], "priority": c["priority"], "reason": reason, "since": first,
                               "latest": t.isoformat(), "last_6h": c["last_6h"]}
            else:
                missed.pop(key, None)  # analysed now, or covered by an incident the analyst has
        items = sorted(missed.values(), key=lambda h: (h["priority"], h["since"]))
        # cumulative over the run, so nothing scrolls away (the list is capped, the count and P1 entries are not)
        keep = [h for h in items if h["priority"] == "P1"]
        keep += [h for h in items if h["priority"] != "P1"][:max(0, 30 - len(keep))]
        queue.emit("holds", t=t.isoformat(), total=len(items), items=keep, now=sorted(set(now)))
        time.sleep(args.sleep)
    print(f"Pass {number}: {caught + false_alarms} `act` flags, escalation followed for {caught}, "
          f"false alarms {false_alarms}", flush=True)
    queue.emit("pass_finished", number=number, opened=opened, failed=failed, caught=caught, false_alarms=false_alarms,
               scored=scored, matched=matched)


def next_ticks():
    """Origins that arrived since the last pass if any, else the replay window."""
    global known_origins
    ticks = source.ticks()
    new = [t for t in ticks if known_origins is not None and t not in known_origins]
    known_origins = set(ticks)
    if new:
        return new
    if args.start:
        ticks = [t for t in ticks if t >= pd.Timestamp(args.start)]
    return ticks[: args.hours]


number = 0
try:
    while True:
        try:
            ticks = next_ticks()
        except Exception as e:
            if not args.loop or number == 0:
                raise
            queue.emit("error", id=run_id, message=f"data source unreachable: {str(e)[:150]}")
            time.sleep(30)
            continue
        if not ticks:
            raise SystemExit("No forecast origin to replay in that window.")
        if number == 0:
            queue.start_log("run_started", run_id=run_id, source=source.name, mode=mode, ticks=len(ticks), loop=args.loop)
            print(f"{run_id}: {len(ticks)} hours per pass from {ticks[0]:%Y-%m-%d %H:00}, source {source.name}, "
                  f"agents {mode}" + (", running until stopped" if args.loop else ""), flush=True)
        number += 1
        one_pass(ticks, number)
        queue.trim()
        get_client().flush()
        if not args.loop:
            break
        time.sleep(max(args.sleep, 1))
finally:  # a stop must not drop the last traces and scores
    get_client().flush()

queue.emit("run_finished", opened=opened, failed=failed)
print(f"\n{opened} incidents queued, {failed} failed, {observability.TOKENS} Mistral tokens (budget {args.token_budget})")
if scored:
    print(f"Eval (escalation_correct): the proposed action matched what followed for {matched} of {scored} incidents")
if args.fixture:
    print("SYNTHETIC data: these figures say nothing about real performance.")
print("Nothing was executed. Review the queue: streamlit run app.py")
