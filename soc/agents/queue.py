"""Incident queue on disk. The replay writes the queue, the UI writes the decisions: one writer per file.
The files two processes write (the on-call records, today's spend) are changed under a file lock."""
import contextlib
import json
import os
import pathlib
import threading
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


def lock(name="harness.lock", wait=False):
    """Exclusive lock `name` in the queue directory: the open file, or None if another process holds it."""
    DIR.mkdir(parents=True, exist_ok=True)
    f = open(DIR / name, "a")
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except OSError:
        f.close()
        return None
    return f


@contextlib.contextmanager
def _shared(name):
    """Around a read-merge-write of a file that two processes write. Released when the file is closed."""
    f = lock(f"{name}.lock", wait=True)
    if f is None:
        raise OSError(f"{name} stays locked by another process")
    with f:
        yield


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
    action LowCardinality(String), approved UInt8, comment String, trace_id String, tokens UInt32,
    score Nullable(UInt8)
) ENGINE = MergeTree ORDER BY decided"""


def store_decision(incident, approved, comment="", score=None):
    """The analyst's decision in ClickHouse, in our own table (A and B's tables are never written)."""
    from hack import data

    c = data.client()
    c.command(DECISIONS_TABLE)
    c.command("ALTER TABLE soc_decisions ADD COLUMN IF NOT EXISTS score Nullable(UInt8)")  # tables made before scoring
    usage = incident["usage"]
    c.insert("soc_decisions", [[incident["id"], incident["run_id"], incident["net"], pd.Timestamp(incident["t"]),
                                incident["priority"], incident["level"], incident["proposed"], incident["action"],
                                int(approved), comment, incident["trace_id"] or "",
                                usage["input_tokens"] + usage["output_tokens"], score]],
             column_names=["incident_id", "run_id", "network", "origin", "priority", "level", "proposed", "action",
                           "approved", "comment", "trace_id", "tokens", "score"])


def stored_decisions(run_id):
    """Decisions already in soc_decisions for this run: {incident_id: {approved, action, comment, score}}. No table: none."""
    from hack import data

    sql = """SELECT incident_id, argMax(approved, decided), argMax(action, decided), argMax(comment, decided),
        {score} FROM soc_decisions WHERE run_id = %(run)s GROUP BY incident_id"""
    try:
        c = data.client()
        try:  # the tuple keeps a latest decision without a score from showing an earlier one's
            rows = c.query(sql.format(score="argMax(tuple(score), decided).1"), parameters={"run": run_id}).result_rows
        except Exception as e:
            if "UNKNOWN_IDENTIFIER" not in str(e):  # a table made before scoring: the next decision adds the column
                raise
            rows = c.query(sql.format(score="NULL"), parameters={"run": run_id}).result_rows
    except Exception as e:
        if "UNKNOWN_TABLE" in str(e) or "does not exist" in str(e):  # the table is created by the first decision
            return {}
        raise
    return {i: {"approved": bool(a), "action": action, "comment": comment, "score": score}
            for i, a, action, comment, score in rows}


def case_file(net, before, last=3):
    """What happened before on this network, one line per incident, with the analyst's decision. Bounded."""
    done, lines = decisions(), []
    for i in sorted((i for i in incidents() if i["net"] == net and i["t"] < before), key=lambda i: i["t"])[-last:]:
        d = done.get(i["id"])
        verdict = "not decided yet" if d is None else "approved" if d["approved"] else "rejected"
        comment = f': "{d["comment"][:100]}"' if d and d.get("comment") else ""
        if d and d.get("score") is not None:
            verdict += f", scored {d['score']}/10"
        lines.append(f"{i['t'][5:16]} {i.get('priority', 'P2')} {i['action']}, analyst: {verdict}{comment}")
    return lines


def spent_today():
    """Mistral tokens spent by the harness in the current 24 h window; survives restarts."""
    s = _read("spend.json", None)
    return s["tokens"] if s and time.time() - s["since"] < 86400 else 0


def add_spend(tokens):
    with _shared("spend.json"):
        s = _read("spend.json", None)
        if not s or time.time() - s["since"] >= 86400:
            s = {"since": time.time(), "tokens": 0}
        _write("spend.json", {**s, "tokens": s["tokens"] + tokens})


_oncall_lock = threading.Lock()  # every open console session writes here, and the live loop


def oncall(card_id):
    """What is kept per on-call card: `since` (when it was first shown), the agents' `incident` or why they `failed`."""
    return _read("oncall.json", {}).get(card_id, {})


def oncall_put(card_id, keep=200, **fields):
    """Merge `fields` into the card's record and return it. The oldest records are dropped past `keep`."""
    with _oncall_lock, _shared("oncall.json"):
        records = _read("oncall.json", {})
        record = records.pop(card_id, {})
        record.update(fields)
        records[card_id] = record
        _write("oncall.json", dict(list(records.items())[-keep:]))
    return record


def decisions():
    return _read("decisions.json", {})


def decide(incident_id, approved, logged, comment="", store_error=None, action=None, score=None):
    """`action` is set when the analyst chose it (on-call screen); the agents' incidents carry their own."""
    _write("decisions.json", {**decisions(), incident_id: {"approved": approved, "logged": logged, "comment": comment,
                                                           "store_error": store_error, "action": action,
                                                           "score": score}})
