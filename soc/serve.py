"""Run the whole service: the console on :8501, the on-call live loop and the harness in a loop. Ctrl+C stops all.

Usage: python -m soc.serve [--from '2018-01-03 03:00'] [--sleep S]
A loop that crashes is restarted, but not if someone pressed Stop in the console."""
import argparse
import signal
import subprocess
import sys
import time

from dotenv import load_dotenv

load_dotenv()
from soc.agents import harness  # noqa: E402

ROOT = harness.ROOT

p = argparse.ArgumentParser()
p.add_argument("--from", dest="start", default="2018-01-03 03:00", help="first forecast origin to replay")
p.add_argument("--sleep", type=int, default=5, help="seconds between hours of log time")
p.add_argument("--waiting", type=int, default=2, help="incidents allowed to wait for a human")
p.add_argument("--port", type=int, default=8501)
args = p.parse_args()
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

ui = subprocess.Popen([sys.executable, "-m", "streamlit", "run", str(ROOT / "app.py"), "--server.headless", "true",
                       "--server.address", "localhost", "--server.port", str(args.port),
                       "--browser.gatherUsageStats", "false"], cwd=ROOT)


def replay():
    run = harness.current()
    harness.start(False, run["hours"] if run else 168, args.sleep, args.waiting, args.start)


def live():
    harness.loop_start(False)


# name -> (running, last run, start, log)
services = {"harness": (harness.running, harness.current, replay, "run.log"),
            "live loop": (harness.loop_running, harness.loop_current, live, "oncall.log")}
backoff, restart_at = dict.fromkeys(services, 5), dict.fromkeys(services, 0.0)
try:
    harness.start(False, 168, args.sleep, args.waiting, args.start)
    live()
    while ui.poll() is None:
        time.sleep(2)
        for name, (running, current, start, log) in services.items():
            if running() or current().get("stopped"):
                continue
            if not restart_at[name]:
                restart_at[name] = time.time() + backoff[name]
                print(f"{name} exited, restarting in {backoff[name]} s:\n{harness.log_tail(5, log)}", flush=True)
                backoff[name] = min(backoff[name] * 2, 300)
            elif time.time() >= restart_at[name]:
                restart_at[name] = 0.0
                start()
except KeyboardInterrupt:
    pass
finally:
    harness.stop()
    harness.loop_stop()
    ui.terminate()
