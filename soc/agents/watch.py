"""The on-call live loop: read the board, and have the agents analyse every network that newly needs a decision.

python -m soc.agents.watch [--fixture] [--interval 15]     (the console starts and stops it, see soc/agents/harness.py)

One analysis at a time, most severe first, and the board is read again after each. The result, or why there is none,
is kept per card in `oncall.json`, where the on-call screen reads it. Nothing is decided and nothing is executed."""
import argparse
import os
import signal
import sys
import time

import pandas as pd
from dotenv import load_dotenv

load_dotenv()
from langfuse import get_client  # noqa: E402

from hack import agent  # noqa: E402
from soc import observability, risk  # noqa: E402
from soc.agents import queue, sources  # noqa: E402

RETRY = 30  # seconds before the data source is tried again
PAUSE = 600  # seconds without agents after three failures in a row: quota or outage


class Stop(BaseException):
    """Asked to stop. Not an Exception, nor a SystemExit: neither handler below may swallow it."""


def _stop(*_):
    raise Stop


def decided(run_id, fixture):
    done = set(queue.decisions())
    if not fixture:
        try:
            done |= set(queue.stored_decisions(run_id))
        except Exception as e:  # at worst a network that is already decided is analysed once more
            print(f"decisions in ClickHouse could not be read: {str(e)[:150]}", flush=True)
    return done


class Loop:
    def __init__(self, fixture):
        self.fixture, self.source, self.memo = fixture, None, {}
        self.budget = int(os.getenv("SOC_TOKEN_BUDGET") or 30000)
        self.reserve = float(os.getenv("SOC_P1_RESERVE") or 0.2)
        self.estimate = int(os.getenv("SOC_INCIDENT_TOKENS") or 10000)  # set aside before an analysis may start
        self.failures, self.paused_until = 0, 0.0

    def hold_reason(self, c):
        """Why this card may not be analysed right now, or None. A possible compromise may use the reserve."""
        limit = self.budget if c["compromise"] else self.budget * (1 - self.reserve)
        if queue.spent_today() + self.estimate > limit:
            return "token budget reached"
        if time.time() < self.paused_until:
            return "agents paused after repeated failures"
        return None

    def analyse(self, c, candidate):
        before = observability.TOKENS
        try:
            if agent.mocked() and not risk.mock_asked():
                queue.oncall_put(c["id"], failed="RuntimeError: MISTRAL_API_KEY is not set")
                return
            incident = risk.analyse(self.source, candidate, pd.Timestamp(c["t"]))
            queue.oncall_put(c["id"], incident=incident, failed=None)
            self.failures = 0
            print(f"{c['net']}: {incident['action']} recommended", flush=True)
        except Exception as e:
            message = f"{type(e).__name__}: {str(e)[:200]}"
            queue.oncall_put(c["id"], failed=message)
            self.failures += 1
            if self.failures >= 3:
                self.paused_until, self.failures = time.time() + PAUSE, 0
            print(f"{c['net']}: agents failed ({message})", flush=True)
        finally:
            if used := observability.TOKENS - before:
                self.estimate = max(self.estimate, used)
                queue.add_spend(used)  # failed analyses spend tokens too
                get_client().flush()

    def tick(self):
        """Read the board and analyse at most one card. True when it did: there may be another one waiting."""
        self.source = self.source or (sources.Fixture() if self.fixture else sources.ClickHouse())
        snap = risk.board(self.source, self.memo)
        done = decided(snap["run_id"], self.fixture)
        todo = [c for c in snap["cards"]
                if c["id"] not in done and not risk.stored_incident(c["id"]) and not risk.failure(c["id"])]
        held = {c["id"]: reason for c in todo if (reason := self.hold_reason(c))}
        free = [c for c in todo if c["id"] not in held]
        status = {"forecast_at": snap["at"].isoformat(), "run_id": snap["run_id"], "held": held}
        if not free:
            report(analysing=None, **status)
            return False
        c = free[0]
        report(analysing={"id": c["id"], "net": c["net"]}, **status)
        self.analyse(c, snap["candidates"][c["id"]])
        report(analysing=None, **status)
        return True


def report(**status):
    queue._write("oncall_loop.json", {"at": time.time(), **status})


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--fixture", action="store_true", help="synthetic data instead of ClickHouse")
    p.add_argument("--interval", type=float, default=15, help="seconds between two reads when nothing is waiting")
    args = p.parse_args()
    lock = queue.lock("oncall.lock")  # held until this process ends
    if lock is None:
        raise SystemExit("Another live loop is already running on this queue: stop it first.")
    signal.signal(signal.SIGTERM, _stop)
    loop = Loop(args.fixture)
    print(f"live loop: reading {'synthetic data' if args.fixture else 'ClickHouse'} every {args.interval:g} s", flush=True)
    try:
        while True:
            try:
                wait = 0 if loop.tick() else args.interval
            except (Exception, SystemExit) as e:  # unreachable data source, or its settings are missing
                loop.source, wait = None, RETRY
                message = f"{type(e).__name__}: {str(e)[:200]}"
                report(analysing=None, held={}, error=message)
                print(f"the board could not be read: {message}", flush=True)
            time.sleep(wait)
    except (Stop, KeyboardInterrupt):
        print("stopped", flush=True)
    finally:  # a stop must not drop the last traces
        get_client().flush()


if __name__ == "__main__":
    sys.exit(main())
