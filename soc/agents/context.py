"""Context budgets: whatever the size of the log, every LLM call has a known, enforced maximum.

A budget may cut the work, never the evidence: protected fields are never trimmed. If they alone don't fit, that
is an error to look at, not something to hide."""
import json
import os
import re

# input, in estimated tokens, per payload
BUDGET = {"tool_result": 750, "case_file": 400, "critic": 2000, "drafter": 2000}
# output cap per reply: a safety stop against runaway replies, not a target. Reasoning counts against it and varies a
# lot at low effort (real runs: ~950 to over 2000 tokens; caps of 1500 and 2000 cut real answers off).
MAX_OUTPUT = {"orchestrator": 6000, "critic": 6000, "drafter": 6000}
PROTECTED = {"accepted_logins", "break_in_attempts", "attacks", "attacks_last_6h", "forecast_per_hour", "level",
             "threshold_6h", "next_6h_median", "next_6h_q90", "priority", "action", "case_file"}


class ContextOverflow(Exception):
    pass


def max_output(agent_name):
    return int(os.getenv(f"SOC_MAX_OUTPUT_{agent_name.upper()}") or MAX_OUTPUT[agent_name])


def tokens(payload):
    """Rough estimate (4 characters per token): no tokenizer to download, and the budgets have margin."""
    return (len(json.dumps(payload, default=str)) + 3) // 4


def _walk(value, trim, trimmed, path=""):
    if isinstance(value, dict):
        return {k: v if k in PROTECTED else _walk(v, trim, trimmed, f"{path}{k}.") for k, v in value.items()}
    if isinstance(value, list):
        if trim and len(value) > 5:
            trimmed.append(path.rstrip("."))
            value = value[:5]
        return [_walk(v, trim, trimmed, path) for v in value]
    if isinstance(value, str):  # may come from the log, i.e. from the attacker: no control characters
        value = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", value)
        if trim and len(value) > 200:
            trimmed.append(path.rstrip("."))
            value = value[:200] + "…"
    return value


def fit(payload, budget):
    """(payload within `budget`, estimated tokens, trimmed fields). Trims only when needed, never PROTECTED."""
    trimmed = []
    out = _walk(payload, False, trimmed)
    if tokens(out) > budget:
        out = _walk(payload, True, trimmed)
    if tokens(out) > budget:
        raise ContextOverflow(f"{tokens(out)} estimated tokens for a budget of {budget}, protected fields included")
    return out, tokens(out), sorted(set(trimmed))
