"""The harness: walk through log time hour by hour, triage every network, open incidents for the ones that trigger.

One pass:  python -m soc.agents.run --fixture --ticks 3
Service:   python -m soc.agents.run --fixture --loop   (runs until stopped; see soc/serve.py)

As a service it first processes hours that newly arrived in the data; when there are none, it starts the replay
window again. Triage is free; agents (Mistral) only run within the token budget and while humans keep up."""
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
p.add_argument("--ticks", type=int, help="hours per pass (default: all held-out days)")
p.add_argument("--holdout-days", type=int, default=7)
p.add_argument("--sleep", type=float, default=0, help="seconds between hours of log time")
p.add_argument("--max-incidents", type=int, default=5, help="one pass: incidents per run; service: waiting for a human")
p.add_argument("--token-budget", type=int, default=int(os.getenv("SOC_TOKEN_BUDGET") or 30000),
               help="Mistral tokens per run; as a service, per 24 h (restarts included)")
p.add_argument("--history", type=int, default=int(os.getenv("SOC_HISTORY_HOURS") or 504), help="window W in hours")
p.add_argument("--max-forecasts", type=int, default=int(os.getenv("SOC_MAX_FORECASTS") or 50), help="per hour")
p.add_argument("--p1-reserve", type=float, default=float(os.getenv("SOC_P1_RESERVE") or 0.2),
               help="share of the token budget kept for possible compromises")
p.add_argument("--cooldown", type=int, default=6, help="hours before the same network can reopen an incident")
p.add_argument("--run-id", help="set by the console to follow the run it started")
args = p.parse_args()
signal.signal(signal.SIGTERM, lambda *_: sys.exit("stopped"))  # exit cleanly, so pending traces are flushed

source = sources.Fixture() if args.fixture else sources.ClickHouse()
run_id = args.run_id or f"replay-{uuid.uuid4().hex[:8]}"
mode = "MOCK" if agent.mocked() else "Mistral"
opened = failed = failures_in_a_row = 0
paused_until = 0.0
processed_until = None


def tokens_used():
    return queue.spent_today() if args.loop else observability.TOKENS


def hold_reason(priority):
    """Why no new incident may be analysed right now, or None. P1 ignores the backlog and uses the reserve."""
    limit = args.token_budget if priority == "P1" else args.token_budget * (1 - args.p1_reserve)
    if tokens_used() >= limit:
        return "token budget reached"
    if time.time() < paused_until:
        return "agents paused after repeated failures"
    if priority == "P1":
        return None
    if args.loop and len(queue.pending()) >= args.max_incidents:
        return "waiting for human decisions"
    if not args.loop and opened >= args.max_incidents:
        return "incident cap reached"


def duplicate_reason(c, t, last):
    """Why this candidate is already covered, or None."""
    if c["priority"] == "P1":  # each successful login is reported once; a newer one opens a new incident
        seen = any(i["net"] == c["net"] and i.get("login_at") == c["login_at"] for i in queue.incidents())
        return "this login is already reported" if seen else None
    if any(i["net"] == c["net"] for i in queue.pending()):
        return "already waiting for you"
    if c["net"] in last and t - last[c["net"]] < pd.Timedelta(hours=args.cooldown):
        return "cooldown after a recent incident"


def open_incident(c, t):
    """Run the agents on one candidate. Returns None on success, else the reason it was not analysed."""
    global opened, failed, failures_in_a_row, paused_until
    net, key = c["net"], f"{run_id}-{opened + failed + 1}"
    queue.emit("incident_started", id=key, net=net, t=t.isoformat(), priority=c["priority"])
    before = observability.TOKENS
    try:
        inc = pipeline.run_incident(source, net, t, c["history"], c["fc"], run_id, priority=c["priority"],
                               case_file=queue.case_file(net, t.isoformat()),
                               on_step=lambda name, sec, out: queue.emit("step", id=key, agent=name, seconds=sec, output=out))
    except Exception as e:  # one failed call must not stop the service
        failed, failures_in_a_row = failed + 1, failures_in_a_row + 1
        if failures_in_a_row >= 3:  # quota or outage: stop hammering the API
            paused_until, failures_in_a_row = time.time() + 600, 0
        message = f"agents failed ({type(e).__name__}: {str(e)[:150]})"
        queue.emit("error", id=key, message=message)
        print(f"  {t:%m-%d %H:00} {net}: {message}", flush=True)
        return "agents failed"
    finally:
        queue.add_spend(observability.TOKENS - before)  # failed incidents spend tokens too
    opened, failures_in_a_row = opened + 1, 0
    if c["truth"] is not None and inc["trace_id"]:
        get_client().create_score(name="escalation_correct", value=int(c["truth"]), data_type="BOOLEAN",
                                  trace_id=inc["trace_id"])
    inc.update(id=key, escalation_happened=c["truth"], login_at=c.get("login_at"),
               history=[[d.isoformat(), float(v)] for d, v in c["history"].iloc[-72:].items()],
               forecast=[[d.isoformat(), float(r.q10), float(r["median"]), float(r.q90)] for d, r in c["fc"].iterrows()])
    queue.add(inc)
    queue.emit("incident", id=key, net=net, action=inc["action"], usage=inc["usage"], trace_id=inc["trace_id"])
    print(f"  {t:%m-%d %H:00} {c['priority']} {net}: {inc['action']} (proposed {inc['proposed']}), "
          f"{inc['usage']['llm_calls']} LLM calls, trace {inc['trace_id']}", flush=True)


def triage(series, t, counts):
    """Rank by risk, code only. P1: possible compromise. P2: forecast escalation. P3: active but not forecast."""
    signals = source.signals(t, pipeline.thresholds()["p1_min_failed"])
    start = t - pd.Timedelta(hours=args.history - 1)
    window = lambda net: series[net].loc[start: t] if net in series else pd.Series(
        0.0, index=pd.date_range(start, t, freq="h"))  # a login from a network without a series is still P1
    histories = {net: s.loc[start: t] for net, s in series.items()}
    active = sorted((n for n, h in histories.items() if pipeline.is_active(h)),
                    key=lambda n: -histories[n].iloc[-pipeline.HORIZON:].sum())
    scored, unscored = active[: args.max_forecasts], active[args.max_forecasts:]
    candidates = []
    for net in list(signals) + [n for n in scored if n not in signals]:
        history = window(net)
        fc = pipeline.predict(history)
        flag = pipeline.triggered(history, fc)
        truth = None
        if net in series:
            ahead = series[net].loc[t + pd.Timedelta(hours=1):].iloc[: pipeline.HORIZON]
            recent = history.iloc[-pipeline.HORIZON:]
            truth = pipeline.escalates(recent, ahead) if len(ahead) == pipeline.HORIZON else None  # read after the forecast
        if truth is not None and net in scored:
            # persistence baseline: the last 6 h repeat themselves
            for name, said in (("timestral", flag), ("persistence", pipeline.escalates(recent, recent))):
                counts[name][("t" if said == truth else "f") + ("p" if said else "n")] += 1
        if net in signals or flag:
            candidates.append({"net": net, "priority": "P1" if net in signals else "P2", "history": history, "fc": fc,
                               "truth": truth, "login_at": signals.get(net, {}).get("login_at"),
                               "last_6h": int(history.iloc[-pipeline.HORIZON:].sum()), "peak": float(fc["q90"].max())})
    candidates.sort(key=lambda c: (c["priority"], -c["peak"]))
    skipped = [{"net": n, "priority": "P3", "reason": "not forecast: over the per-hour forecast cap",
                "last_6h": int(histories[n].iloc[-pipeline.HORIZON:].sum())} for n in unscored if n not in signals]
    return active, candidates, skipped


def one_pass(series, ticks, number):
    counts = {k: {"tp": 0, "fp": 0, "fn": 0, "tn": 0} for k in ("timestral", "persistence")}
    last = {}
    for k, t in enumerate(ticks, 1):
        active, candidates, skipped = triage(series, t, counts)
        queue.emit("tick", k=k, total=len(ticks), number=number, t=t.isoformat(), n_active=len(active),
                   n_triggered=len(candidates), triggered=[c["net"] for c in candidates][:6],
                   tokens=tokens_used(), budget=args.token_budget)
        held = []
        for c in candidates:
            reason = duplicate_reason(c, t, last) or hold_reason(c["priority"]) or open_incident(c, t)
            if reason:
                held.append({"net": c["net"], "priority": c["priority"], "reason": reason, "last_6h": c["last_6h"]})
            else:
                last[c["net"]] = t
        held += skipped
        # always emitted, even empty: what was not analysed is never hidden (the list is capped, the count is not)
        queue.emit("holds", t=t.isoformat(), total=len(held), items=held[:30])
        time.sleep(args.sleep)

    results = {}
    print(f"Pass {number}: escalation over the forecast network-hours (not only the incidents opened):")
    for name, c in counts.items():
        flagged_total, real = c["tp"] + c["fp"], c["tp"] + c["fn"]
        results[name] = {"caught": c["tp"], "real": real, "precision": c["tp"] / flagged_total if flagged_total else None,
                         "recall": c["tp"] / real if real else None}
        pct = lambda v: "n/a" if v is None else f"{v:.0%}"
        print(f"  {name:11} flagged {c['tp']}/{real} real escalations, "
              f"precision {pct(results[name]['precision'])}, recall {pct(results[name]['recall'])}")
    queue.emit("pass_finished", number=number, opened=opened, failed=failed, results=results)


def load():
    """The hours to process and the bounded data they need: new hours if some arrived, else the replay window."""
    end = source.end()
    if processed_until is not None and end > processed_until:
        ticks = pd.date_range(processed_until + pd.Timedelta(hours=1), end, freq="h")[-args.holdout_days * 24:]
    else:
        ticks = pd.date_range(end - pd.Timedelta(days=args.holdout_days) + pd.Timedelta(hours=1), end, freq="h")
        ticks = ticks[: args.ticks]
    span = int((end - ticks[0]) / pd.Timedelta(hours=1)) + 1
    return end, ticks, source.series(end, args.history + span, span + 24)


number = 0
while True:
    try:
        end, ticks, series = load()  # reloaded each pass: new data is picked up, old data falls out of the window
    except Exception as e:
        if not args.loop or number == 0:
            raise
        queue.emit("error", id=run_id, message=f"data source unreachable: {str(e)[:150]}")
        time.sleep(30)
        continue
    if number == 0:
        if not args.loop:
            queue.reset()  # a one-off run starts clean; the service keeps incidents and decisions
        queue.start_log("run_started", run_id=run_id, source=source.name, mode=mode, networks=len(series),
                        ticks=len(ticks), loop=args.loop)
        print(f"{run_id}: {len(series)} networks, {len(ticks)} hours per pass, source {source.name}, agents {mode}"
              + (", running until stopped" if args.loop else ""), flush=True)
    number += 1
    one_pass(series, ticks, number)
    processed_until = end
    queue.trim()
    get_client().flush()
    if not args.loop:
        break
    time.sleep(max(args.sleep, 1))

queue.emit("run_finished", opened=opened, failed=failed)
print(f"\n{opened} incidents queued, {failed} failed, {observability.TOKENS} Mistral tokens (budget {args.token_budget})")
if args.fixture:
    print("SYNTHETIC data: these figures say nothing about real performance.")
print("Nothing was executed. Review the queue: streamlit run app.py")
