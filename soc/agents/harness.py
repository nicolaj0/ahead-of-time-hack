"""Start, follow and stop the two services: the replay harness (python -m soc.agents.run --loop) and the on-call live
loop (python -m soc.agents.watch). Each runs as its own process: UI reruns don't touch it."""
import json
import os
import pathlib
import subprocess
import sys
import time
import uuid

from . import queue

ROOT = pathlib.Path(__file__).resolve().parents[2]
_procs = {}  # handles of the runs started by this UI server
LOOP_INTERVAL = 15  # seconds between two reads of the live loop, and how long the console caches the board


def _current(name):
    p = queue.DIR / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _alive(run):
    if not run or run.get("stopped"):
        return False
    if run["pid"] in _procs:
        return _procs[run["pid"]].poll() is None
    if os.name == "nt":  # after a UI restart on Windows we cannot probe safely
        return False
    try:
        os.kill(run["pid"], 0)
    except OSError:
        return False
    return True


def _spawn(args, log_name):
    queue.DIR.mkdir(parents=True, exist_ok=True)
    with open(queue.DIR / log_name, "w", encoding="utf-8") as log:
        proc = subprocess.Popen([sys.executable, "-u", "-m", *args], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    _procs[proc.pid] = proc
    return proc.pid


def _terminate(pid):
    proc = _procs.get(pid)
    if proc:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
    else:
        os.kill(pid, 15)


def current():
    return _current("run.json")


def _save(run):
    queue._write("run.json", run)


def running():
    run = current()
    if not _alive(run):
        return False
    return run["pid"] in _procs or not any(
        e["kind"] == "run_finished" and e["at"] > run["at"] for e in queue.events())


def start(fixture, hours, pace, max_incidents, start_at=None):
    if running():
        return
    run_id = f"replay-{uuid.uuid4().hex[:8]}"
    cmd = ["soc.agents.run", "--run-id", run_id, "--hours", str(hours),
           "--sleep", str(pace), "--max-incidents", str(max_incidents), "--loop"]
    cmd += (["--fixture"] if fixture else []) + (["--from", start_at] if start_at else [])
    pid = _spawn(cmd, "run.log")
    _save({"run_id": run_id, "pid": pid, "hours": hours, "at": time.time(),  # the rest: to start it again
           "fixture": fixture, "pace": pace, "max_incidents": max_incidents, "start_at": start_at})


def stop():
    run = current()
    if not run or not running():
        return
    _terminate(run["pid"])
    _save({**run, "stopped": True})


def loop_current():
    return _current("oncall_run.json")


def loop_running():
    return _alive(loop_current())


def loop_start(fixture, interval=LOOP_INTERVAL):
    if loop_running():
        return
    (queue.DIR / "oncall_loop.json").unlink(missing_ok=True)  # the last run's status says nothing about this one
    pid = _spawn(["soc.agents.watch", "--interval", str(interval)] + (["--fixture"] if fixture else []), "oncall.log")
    queue._write("oncall_run.json", {"pid": pid, "at": time.time(), "fixture": fixture, "interval": interval})


def loop_stop():
    run = loop_current()
    if not run or not loop_running():
        return
    _terminate(run["pid"])
    queue._write("oncall_run.json", {**run, "stopped": True})


def loop_status():
    """What the running live loop last said about itself (soc/agents/watch.py), or {}."""
    return (_current("oncall_loop.json") or {}) if loop_running() else {}


def loop_trace():
    """What the live loop did, oldest first: of the running loop, or of the last one once it has ended."""
    return (_current("oncall_loop.json") or {}).get("trace", [])


def log_tail(lines=15, name="run.log"):
    p = queue.DIR / name
    return "\n".join(p.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]) if p.exists() else ""
