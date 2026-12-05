"""The on-call live loop: read the board, and have the agents analyse every network that newly needs a decision.

python -m soc.agents.watch [--fixture] [--interval 15]     (the console starts and stops it, see soc/agents/harness.py)

One analysis at a time, most severe first, and the board is read again after each. The result, or why there is none,
is kept per card in `oncall.json`, where the on-call screen reads it. What the loop and the agents are doing right now,
and a short trace of what they did, is in `oncall_loop.json`. Nothing is decided and nothing is executed."""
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
from soc.agents import pipeline, queue, sources  # noqa: E402

RETRY = 30  # seconds before the data source is tried again
PAUSE = 600  # seconds without agents after three failures in a row: quota or outage
TRACE = 40  # entries of the trace that are kept
DOING = {"data": "reading 24 h of SSH activity", "forecast": "reading the forecast for the next 6 h",
         "orchestrator": "choosing an action", "critic": "checking the proposal", "drafter": "writing the ticket"}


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
        self.status, self.trace, self.analysing, self.held = {}, [], None, {}

    def publish(self):
        queue._write("oncall_loop.json", {"at": time.time(), **self.status, "analysing": self.analysing,
                                          "trace": self.trace})

    def report(self, **status):
        self.status = status
        self.publish()

    def note(self, kind, text, **fields):
        """Add to the trace. A read or an error that only repeats the last entry is counted, not listed again."""
        last = self.trace[-1] if self.trace else {}
        if kind in ("read", "error") and (last.get("kind"), last.get("text")) == (kind, text):
            last.update(at=time.time(), count=last.get("count", 1) + 1)
        else:
            self.trace = [*self.trace, {"at": time.time(), "kind": kind, "text": text, **fields}][-TRACE:]
        self.publish()

    def begin(self, name):
        self.analysing["running"][name] = time.time()
        self.note("begin", f"{name}: {DOING[name]}", agent=name)

    def step(self, name, seconds, output):
        self.analysing["running"].pop(name, None)
        result = pipeline.summary(name, output)
        self.analysing["steps"].append({"agent": name, "seconds": seconds, "result": result})
        self.note("step", f"{name}: {result} ({seconds:.1f} s)", agent=name)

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
                self.note("failed", f"{c['net']}: agents failed (MISTRAL_API_KEY is not set)")
                return
            incident = risk.analyse(self.source, candidate, pd.Timestamp(c["t"]),
                                    on_begin=self.begin, on_step=self.step)
            queue.oncall_put(c["id"], incident=incident, failed=None)
            self.failures = 0
            self.note("done", f"{c['net']}: {pipeline.LABEL[incident['action']]} recommended "
                              f"({incident['seconds']:.1f} s)")
            print(f"{c['net']}: {incident['action']} recommended", flush=True)
        except Exception as e:
            message = f"{type(e).__name__}: {str(e)[:200]}"
            queue.oncall_put(c["id"], failed=message)
            self.failures += 1
            if self.failures >= 3:
                self.paused_until, self.failures = time.time() + PAUSE, 0
            self.note("failed", f"{c['net']}: agents failed ({message})")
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
        self.report(forecast_at=snap["at"].isoformat(), run_id=snap["run_id"], held=held)
        self.note("read", f"Read the forecast of {snap['at']:%H:%M}: {len(snap['cards'])} at risk, "
                          f"{len(todo)} to analyse")
        for c in todo:
            if c["id"] in held and self.held.get(c["id"]) != held[c["id"]]:
                self.note("held", f"{c['net']} held back: {held[c['id']]}")
        self.held = held
        if not free:
            return False
        c = free[0]
        self.analysing = {"id": c["id"], "net": c["net"], "started": time.time(), "running": {}, "steps": []}
        self.note("start", f"Analysing {c['net']}" + (" (possible compromise)" if c["compromise"] else ""))
        try:
            self.analyse(c, snap["candidates"][c["id"]])
        finally:
            self.analysing = None
            self.publish()
        return True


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
                loop.report(held={}, error=message)
                loop.note("error", f"The board could not be read: {message}")
                print(f"the board could not be read: {message}", flush=True)
            time.sleep(wait)
    except (Stop, KeyboardInterrupt):
        print("stopped", flush=True)
    finally:  # a stop must not drop the last traces
        get_client().flush()


if __name__ == "__main__":
    sys.exit(main())
