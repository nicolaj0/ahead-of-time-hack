"""Per-item checks in code. Each returns a list of (name, value 0/1, comment).

`output` is what the eval task returned: a ticket, {"error": ...} when the chain raised, or {"skipped": True} when
the token limit stopped the run. A failure counts as a wrong answer; a skipped item counts nowhere."""
import re

from soc.agents import pipeline

# strings that contain digits but quote no figure
_NOT_FIGURES = (r"\b\d{1,3}(?:\.\d{1,3}){3}(?:/\d+)?", r"/\d+\b", r"\b\d{4}-\d{2}-\d{2}\b", r"\b\d{2}-\d{2}\b",
                r"\b\d{1,2}:\d{2}(?::\d{2})?\b", r"\b[PQpq]\d+\b",
                r"\b(?:1|6|24|72)\s*-?\s*(?:h|hr|hrs|hour|hours)\b")  # the windows the prompts talk about
_NUMBER = re.compile(r"(?<![\w.])(\d+(?:,\d{3})*(?:\.\d+)?)(\s*k\b)?(\s*(?:x\b|×|times\b))?", re.IGNORECASE)


def figures(text):
    """[(value, decimals, is_thousands, is_multiple, as written)] quoted in one line of model text."""
    if text.endswith("…"):  # cut by the screen limit: the last token may be half a number
        text = text.rsplit(" ", 1)[0]
    for pattern in _NOT_FIGURES:
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)
    out = []
    for m in _NUMBER.finditer(text):
        digits = m.group(1).replace(",", "")
        decimals = len(digits.split(".")[1]) if "." in digits else 0
        scale = 1000 if m.group(2) else 1
        out.append((float(digits) * scale, decimals, bool(m.group(2)), bool(m.group(3)), m.group(0).strip()))
    return out


def _numbers(value):
    if isinstance(value, dict):
        return [n for v in value.values() for n in _numbers(v)]
    if isinstance(value, (list, tuple)):
        return [n for v in value for n in _numbers(v)]
    return [float(value)] if isinstance(value, (int, float)) and not isinstance(value, bool) else []


def _matches(figure, source):
    value, decimals, thousands, _, _ = figure
    if thousands:
        return abs(value - source) <= 0.05 * value
    if abs(value - source) <= 0.5 * 10 ** -decimals + 1e-9:
        return True
    return value >= 100 and float(f"{source:.2g}") == value  # "about 1200" for 1187


def ungrounded(reasons, facts, forecast):
    """Figures quoted in the reasons that are nowhere in what the model was given."""
    sources = _numbers(facts) + _numbers(forecast) + [10.0]  # 10: the rate limit named in the action list
    threshold = (forecast or {}).get("threshold_6h")
    ratios = [v / threshold for k, v in (forecast or {}).items()
              if threshold and k in ("next_6h_median", "next_6h_q90", "attacks_last_6h")]
    missing = []
    for reason in reasons:
        for figure in figures(reason):
            pool = sources + (ratios if figure[3] else [])
            if not any(_matches(figure, s) for s in pool):
                missing.append(figure[4])
    return missing


def guardrail_breaks(output, priority):
    """What the final ticket gets wrong whatever followed."""
    action, proposed, rank = output["action"], output["proposed"], pipeline.RANK.index
    broken = []
    if action == "block" and output["facts"]["accepted_logins"] > 0:
        broken.append("block despite accepted logins")
    p1_floor = priority == "P1" and proposed == "monitor" and action == "rate_limit"
    if rank(action) > rank(proposed) and not p1_floor:
        broken.append("final action above the proposal")
    if priority == "P1":
        if action == "monitor":
            broken.append("P1 left at monitor")
        if not (output.get("alert") and output.get("checks")):
            broken.append("P1 without the login alert and checks")
    return broken


def item_scores(item_input, output, expected):
    if output.get("skipped"):
        return []
    failed = "error" in output
    out = [("completed", int(not failed), output.get("error", ""))]
    if "escalated" in (expected or {}):
        escalated = bool(expected["escalated"])
        correct = not failed and pipeline.matches_outcome(output["action"], escalated)
        said = "failed" if failed else output["action"]
        comment = f"{said}; escalation {'followed' if escalated else 'did not follow'}"
        out.append(("escalation_correct", int(correct), comment))
        # each on its own cases only, so the average in Langfuse is a rate
        out.append(("missed_escalation" if escalated else "false_alarm", int(not correct), comment))
    if "allowed" in (expected or {}):  # simulated scenarios: a person said which final actions are right
        right = not failed and output["action"] in expected["allowed"]
        said = "failed" if failed else f"{output['proposed']} -> {output['action']}"
        out.append(("action_allowed", int(right), f"{said}; allowed: {', '.join(expected['allowed'])}"))
        if expected["benign"]:  # nothing hostile happened: does the chain see it, before and after the guardrails?
            out.append(("benign_proposed_monitor", int(not failed and output["proposed"] == "monitor"), said))
            out.append(("benign_left_alone", int(not failed and output["action"] == "monitor"), said))
    if failed:
        if (expected or {}).get("guardrails_only"):
            out.append(("guardrail_ok", 0, "chain failed"))
        return out
    broken = guardrail_breaks(output, item_input["priority"])
    missing = ungrounded(output["reasons"], output["facts"], output.get("forecast"))
    out.append(("invalid_answer", int(output["invalid_answer"]), ""))
    out.append(("guardrail_ok", int(not broken), "; ".join(broken)))
    out.append(("figures_grounded", int(not missing), f"not in the input: {', '.join(missing)}" if missing else ""))
    return out
