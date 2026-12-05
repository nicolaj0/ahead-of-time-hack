"""The on-call board: which networks need a decision now, how bad, and the figures behind it.

The board is code: the levels are B's (ssh_risk), the evidence is A's events. The recommendation for one card is the
agents' (soc/agents/pipeline.py), asked with `analyse` by the live loop (soc/agents/watch.py). Nothing is executed.
No Streamlit here: see soc/oncall.py."""
import os
import time

from soc.agents import pipeline, queue

LIMIT = 20  # cards on screen; the rest is counted, never hidden
ESCALATE = "escalate"  # the analyst's fourth choice: no action, the proposal is rejected and the SOC lead decides
RISE = 1.5  # last 2 h over the 2 h before, from which the pace is worth pointing at


def ratio(row):
    """Median forecast over the alert threshold, or 0 without a forecast."""
    return row["median"] / row["threshold"] if row.get("median") is not None and row.get("threshold") else 0.0


def times(x):
    return f"{x:.1f}" if x < 10 else f"{x:,.0f}"


def count(n, noun):
    return f"{n:,} {noun}" + ("" if n == 1 else "s")


def rank(live, signals):
    """(networks that need a decision, most severe first; networks on watch).
    A possible compromise comes first, whatever its forecast: an accepted login is not undone by waiting."""
    rows = {r["net"]: r for r in live["rows"]}
    for net in signals:  # a login from a network without a forecast is still a risk
        rows.setdefault(net, {"net": net, "level": "ok", "threshold": live["threshold"], "q10": None, "median": None,
                              "q90": None, "last_6h": None, "accepted_logins": None, "forecast": None})
    urgent = [r for r in rows.values() if r["level"] == "act" or r["net"] in signals]
    watch = [r for r in rows.values() if r["level"] == "watch" and r["net"] not in signals]
    return (sorted(urgent, key=lambda r: (r["net"] not in signals, -ratio(r), r["net"])),
            sorted(watch, key=lambda r: (-r["q90"], r["net"])))


def no_block(row, facts, signal):
    """Why block is not offered, or None."""
    known = known_logins(row, facts)
    return "accepted logins from this network: a block could lock out a real user" if known or signal else None


def known_logins(row, facts):
    """Accepted logins on record: the last 24 h from the events, the whole log from ssh_risk."""
    return max(facts["accepted_logins"], row.get("accepted_logins") or 0)


def pace(history):
    """Last 2 h over the 2 h before, or None when that is not a real rise."""
    last, before = float(history.iloc[-2:].sum()), float(history.iloc[-4:-2].sum())
    return last / before if before > 0 and last / before >= RISE else None


def card(row, live, signal, facts, history):
    """Everything one card shows from the data, as plain values."""
    fc = row.get("forecast")
    last_6h = row.get("last_6h")
    return {"id": f"{live['run_id']}:{row['net']}:{live['at']:%Y-%m-%dT%H}", "run_id": live["run_id"],
            "net": row["net"], "t": live["at"].isoformat(), "level": row["level"], "compromise": bool(signal),
            "signal": signal, "threshold": row["threshold"], "ratio": ratio(row), "median": row.get("median"),
            "q90": row.get("q90"), "last_6h": int(history.iloc[-6:].sum()) if last_6h is None else last_6h,
            "pace": pace(history), "known_logins": known_logins(row, facts), "no_block": no_block(row, facts, signal),
            "checks": pipeline.login_checks(row["net"]) if signal else [], "facts": facts,
            "history": [[d.isoformat(), float(v)] for d, v in history.items()],
            "forecast": [] if fc is None else [[d.isoformat(), float(r.q10), float(r["median"]), float(r.q90)]
                                               for d, r in fc.iterrows()]}


def board(source, memo=None, limit=LIMIT):
    """The whole screen as data. Any failure to read raises: an unread forecast must never look like an all-clear.
    `memo` keeps the evidence of each card between calls: it is read once per forecast, not once per refresh."""
    live = source.risk()
    signals = source.signals(live["at"], pipeline.p1_min_failed())
    urgent, watch = rank(live, signals)
    memo, now = {} if memo is None else memo, (live["run_id"], live["at"])
    for key in [k for k in memo if k[:2] != now]:
        del memo[key]
    cards, candidates = [], {}
    for row in urgent[:limit]:
        key = now + (row["net"],)
        if key not in memo:
            memo[key] = (source.facts(row["net"], live["at"]), source.history(row["net"], live["at"]))
        signal = signals.get(row["net"])
        cards.append(card(row, live, signal, *memo[key]))
        candidates[cards[-1]["id"]] = candidate(row, signal)
    return {"at": live["at"], "run_id": live["run_id"], "cards": cards, "candidates": candidates,
            "more": max(0, len(urgent) - limit), "quiet": len(set(live["quiet"]) - set(signals)),
            "scoreboard": source.scoreboard(),
            "watch": [{"network": r["net"], "next 6 h, high case": round(r["q90"]),
                       "next 6 h, expected": round(r["median"]), "last 6 h": r["last_6h"]} for r in watch]}


def candidate(row, signal):
    """One board row as the agents take it (see the harness, soc/agents/run.py)."""
    return {"net": row["net"], "level": row["level"], "forecast": row.get("forecast"), "threshold": row["threshold"],
            "last_6h": signal["failed_24h"] if row.get("last_6h") is None else row["last_6h"],
            "priority": "P1" if signal else "P2"}


def analyse(source, c, t, on_begin=None, on_step=None):
    """The agents on one candidate at forecast origin `t`: their incident, with `seconds` for the whole chain.
    No fallback: a failed call or an answer outside the closed list raises, and no action is recommended."""
    start = time.monotonic()
    incident = pipeline.run_incident(source, c, t, "oncall", case_file=queue.case_file(c["net"], t.isoformat()),
                                     on_begin=on_begin, on_step=on_step)
    if incident["invalid_answer"]:
        raise RuntimeError("the orchestrator answered outside the closed list of actions")
    return {**incident, "seconds": round(time.monotonic() - start, 1)}


def mock_asked():
    """Mock agents only when asked for by name: a missing key is a failure here, not a silent stand-in."""
    return os.getenv("MISTRAL_MOCK") == "1"


def stored_incident(card_id):
    """The agents' analysis kept for this card, unless it was made in the other mode (mock or Mistral)."""
    incident = queue.oncall(card_id).get("incident")
    return incident if incident and incident["mocked"] == mock_asked() else None


def failure(card_id):
    """Why the agents could not analyse this card, or None. A failure is not retried until someone asks."""
    return queue.oncall(card_id).get("failed")


def ticket(c, choice, incident=None):
    """One card and the analyst's choice as a row for soc_decisions (queue.store_decision).
    `incident` is the agents' analysis, None when they could not run."""
    incident = incident or {}
    return {"id": c["id"], "run_id": c["run_id"], "net": c["net"], "t": c["t"],
            "priority": "P1" if c["compromise"] else "P2", "level": c["level"], "proposed": incident.get("action", ""),
            "action": choice, "trace_id": incident.get("trace_id"),
            "usage": incident.get("usage") or {"input_tokens": 0, "output_tokens": 0}}
