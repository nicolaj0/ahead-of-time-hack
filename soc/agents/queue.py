"""Incident queue on disk. The replay writes the queue, the UI writes the decisions: one writer per file."""
import json
import os
import pathlib
import time

import pandas as pd

DIR = pathlib.Path(os.getenv("SOC_QUEUE_DIR") or pathlib.Path(__file__).resolve().parents[2] / "data" / "soc")


def _read(name, empty):
    p = DIR / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else empty


def _write(name, value):
    DIR.mkdir(parents=True, exist_ok=True)
    _replace(DIR / name, json.dumps(value, indent=1))


def _replace(path, text):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def incidents():
    return _read("queue.json", [])


def lock():
    """Exclusive lock on this queue directory for a harness: the open file, or None if another one holds it."""
    DIR.mkdir(parents=True, exist_ok=True)
    f = open(DIR / "harness.lock", "a")
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def emit(kind, **fields):
    """Append one event of the agent loop; the UI reads this log while the harness runs."""
    DIR.mkdir(parents=True, exist_ok=True)
    with open(DIR / "events.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"kind": kind, "at": time.time(), **fields}, default=str) + "\n")


def start_log(kind, **fields):
    """New run: the event log starts again; incidents and decisions are never erased."""
    (DIR / "events.jsonl").unlink(missing_ok=True)
    emit(kind, **fields)


def trim(keep=600):
    """Bound the log of a long-running service, keeping its first line (the run description)."""
    p = DIR / "events.jsonl"
    lines = p.read_text(encoding="utf-8").splitlines(True) if p.exists() else []
    if len(lines) > keep + 1:
        _replace(p, "".join(lines[:1] + lines[-keep:]))


def events():
    p = DIR / "events.jsonl"
    out = []
    for line in p.read_text(encoding="utf-8").splitlines() if p.exists() else []:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:  # line still being written
            pass
    return out


def add(incident, keep_decided=50):
    items, done = incidents() + [incident], decisions()
    old = [i["id"] for i in items if i["id"] in done][:-keep_decided]  # waiting incidents are never dropped
    _write("queue.json", [i for i in items if i["id"] not in old])


def pending():
    done = decisions()
    return [i for i in incidents() if i["id"] not in done]


DECISIONS_TABLE = """CREATE TABLE IF NOT EXISTS soc_decisions (
    decided DateTime DEFAULT now(), incident_id String, run_id String, network String, origin DateTime,
    priority LowCardinality(String), level LowCardinality(String), proposed LowCardinality(String),
    action LowCardinality(String), approved UInt8, comment String, trace_id String, tokens UInt32
) ENGINE = MergeTree ORDER BY decided"""


def store_decision(incident, approved, comment=""):
    """The analyst's decision in ClickHouse, in our own table (A and B's tables are never written)."""
    from hack import data

    c = data.client()
    c.command(DECISIONS_TABLE)
    usage = incident["usage"]
    c.insert("soc_decisions", [[incident["id"], incident["run_id"], incident["net"], pd.Timestamp(incident["t"]),
                                incident["priority"], incident["level"], incident["proposed"], incident["action"],
                                int(approved), comment, incident["trace_id"] or "",
                                usage["input_tokens"] + usage["output_tokens"]]],
             column_names=["incident_id", "run_id", "network", "origin", "priority", "level", "proposed", "action",
                           "approved", "comment", "trace_id", "tokens"])


def case_file(net, before, last=3):
    """What happened before on this network, one line per incident, with the analyst's decision. Bounded."""
    done, lines = decisions(), []
    for i in sorted((i for i in incidents() if i["net"] == net and i["t"] < before), key=lambda i: i["t"])[-last:]:
        d = done.get(i["id"])
        verdict = "not decided yet" if d is None else "approved" if d["approved"] else "rejected"
        comment = f': "{d["comment"][:100]}"' if d and d.get("comment") else ""
        lines.append(f"{i['t'][5:16]} {i.get('priority', 'P2')} {i['action']}, analyst: {verdict}{comment}")
    return lines


def spent_today():
    """Mistral tokens spent by the harness in the current 24 h window; survives restarts."""
    s = _read("spend.json", None)
    return s["tokens"] if s and time.time() - s["since"] < 86400 else 0


def add_spend(tokens):
    s = _read("spend.json", None)
    if not s or time.time() - s["since"] >= 86400:
        s = {"since": time.time(), "tokens": 0}
    _write("spend.json", {**s, "tokens": s["tokens"] + tokens})


def decisions():
    return _read("decisions.json", {})


def decide(incident_id, approved, logged, comment="", store_error=None):
    _write("decisions.json", {**decisions(), incident_id: {"approved": approved, "logged": logged, "comment": comment,
                                                           "store_error": store_error}})
