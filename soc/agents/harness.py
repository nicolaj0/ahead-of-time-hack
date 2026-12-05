"""Start, follow and stop the harness service (python -m soc.agents.run --loop). It runs as its own process: UI reruns don't touch it."""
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


def current():
    p = queue.DIR / "run.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _save(run):
    queue._write("run.json", run)


def running():
    run = current()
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
    return not any(e["kind"] == "run_finished" and e["at"] > run["at"] for e in queue.events())


def start(fixture, hours, pace, max_incidents, start_at=None, fresh_net=None, force_net=None):
    if running():
        return
    run_id = f"replay-{uuid.uuid4().hex[:8]}"
    cmd = [sys.executable, "-u", "-m", "soc.agents.run", "--run-id", run_id, "--hours", str(hours),
           "--sleep", str(pace), "--max-incidents", str(max_incidents), "--loop"]
    cmd += (["--fixture"] if fixture else []) + (["--from", start_at] if start_at else [])
    cmd += (["--fresh-net", fresh_net] if fresh_net else []) + (["--force-net", force_net] if force_net else [])
    queue.DIR.mkdir(parents=True, exist_ok=True)
    with open(queue.DIR / "run.log", "w", encoding="utf-8") as log:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    _procs[proc.pid] = proc
    _save({"run_id": run_id, "pid": proc.pid, "hours": hours, "at": time.time(),  # the rest: to start it again
           "fixture": fixture, "pace": pace, "max_incidents": max_incidents, "start_at": start_at})


def stop():
    run = current()
    if not run or not running():
        return
    proc = _procs.get(run["pid"])
    if proc:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
    else:
        os.kill(run["pid"], 15)
    _save({**run, "stopped": True})


def log_tail(lines=15):
    p = queue.DIR / "run.log"
    return "\n".join(p.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]) if p.exists() else ""
