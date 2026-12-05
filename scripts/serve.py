"""Run the whole service: the console on :8501 plus the harness in a loop. Ctrl+C stops both.

Usage: python scripts/serve.py [--fixture] [--sleep S]
The harness is restarted if it crashes, but not if someone pressed Stop in the console."""
import argparse
import pathlib
import signal
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dotenv import load_dotenv  # noqa: E402

load_dotenv()
from hack import harness  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("--fixture", action="store_true", help="synthetic data instead of ClickHouse")
p.add_argument("--sleep", type=int, default=5, help="seconds between hours of log time")
p.add_argument("--waiting", type=int, default=2, help="incidents allowed to wait for a human")
p.add_argument("--port", type=int, default=8501)
args = p.parse_args()
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

ui = subprocess.Popen([sys.executable, "-m", "streamlit", "run", str(ROOT / "app.py"), "--server.headless", "true",
                       "--server.address", "localhost", "--server.port", str(args.port),
                       "--browser.gatherUsageStats", "false"], cwd=ROOT)
backoff, restart_at = 5, 0.0
try:
    harness.start(args.fixture, 168, args.sleep, args.waiting)
    while ui.poll() is None:
        time.sleep(2)
        run = harness.current()
        if harness.running() or run.get("stopped"):
            continue
        if not restart_at:
            restart_at = time.time() + backoff
            print(f"harness exited, restarting in {backoff} s:\n{harness.log_tail(5)}", flush=True)
            backoff = min(backoff * 2, 300)
        elif time.time() >= restart_at:
            restart_at = 0.0
            harness.start(args.fixture, run["hours"], args.sleep, args.waiting)
except KeyboardInterrupt:
    pass
finally:
    harness.stop()
    ui.terminate()
