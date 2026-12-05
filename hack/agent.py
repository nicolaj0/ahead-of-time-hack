"""Agent: reads the forecast and proposes ONE action. It executes nothing: a human approves or rejects it,
and the decision is recorded in Langfuse on the same trace as the proposal."""
import json
import os

from langfuse import get_client, observe, propagate_attributes

SYSTEM = """You are a decision-support agent. You are given the recent history of a time series, a probabilistic
forecast (q10, median, q90) and the business context. Propose ONE concrete action, with dates and figures.
Rely on the quantiles (e.g. "90% chance of staying below X"), not only on the median.
You execute nothing: a human approves your proposal.
Answer only in JSON: {"action": str, "justification": str, "risk": str, "confidence": "low|medium|high"}"""


def mocked():
    """Mock mode: MISTRAL_MOCK=1, or no key. The UI shows it, so it is never mistaken for the real thing."""
    return os.getenv("MISTRAL_MOCK") == "1" or not os.getenv("MISTRAL_API_KEY")


def who():
    """Who ran this trace: LANGFUSE_USER from .env, as user_id and tag (shared keys, one name each)."""
    user = os.getenv("LANGFUSE_USER", "").strip()
    return {"user_id": user, "tags": [user]} if user else {}


def summarize(history, fc, bt=None, lookback=28):
    """Compact facts sent to the model: what it reads is exactly what gets traced."""
    recent = history.dropna().iloc[-lookback:]
    peak = fc["q90"].idxmax()
    facts = {
        "recent_mean": round(float(recent.mean()), 2),
        "recent_period": f"{recent.index[0]:%Y-%m-%d} -> {recent.index[-1]:%Y-%m-%d}",
        "forecast": [{"date": f"{d:%Y-%m-%d}", "q10": round(float(r.q10), 1), "median": round(float(r["median"]), 1),
                      "q90": round(float(r.q90), 1)} for d, r in fc.iterrows()],
        "q90_peak": {"date": f"{peak:%Y-%m-%d}", "value": round(float(fc.loc[peak, "q90"]), 1)},
    }
    if bt:
        facts["backtest_reliability"] = {"mape": round(bt["mape"], 3), "gain_vs_naive": round(bt["gain"], 3),
                                         "q10_q90_coverage": round(bt["coverage_80"], 2)}
    return facts


def text_of(content):
    """Text of a Mistral answer. Reasoning models (Magistral, recent Large) return a list of chunks:
    "thinking" chunks, then "text" chunks; only the text is the answer."""
    if isinstance(content, str) or content is None:
        return content or ""
    parts = []
    for chunk in content:
        kind = getattr(chunk, "type", None) or (chunk.get("type") if isinstance(chunk, dict) else None)
        if kind == "text":
            parts.append(getattr(chunk, "text", None) or (chunk.get("text", "") if isinstance(chunk, dict) else ""))
    return "".join(parts)


@observe(as_type="generation", name="mistral")
def _ask_mistral(messages):
    try:
        from mistralai.client import Mistral  # SDK v3
    except ImportError:
        from mistralai import Mistral  # SDK v1/v2
    model = os.getenv("MISTRAL_MODEL", "mistral-large-latest")
    r = Mistral(api_key=os.environ["MISTRAL_API_KEY"]).chat.complete(
        model=model, messages=messages, response_format={"type": "json_object"}, temperature=0.2)
    try:
        get_client().update_current_generation(model=model, usage_details={
            "input": r.usage.prompt_tokens, "output": r.usage.completion_tokens})
    except Exception:
        pass
    return text_of(r.choices[0].message.content)


def _mock(facts):
    base, peak = facts["recent_mean"], facts["q90_peak"]
    rise = peak["value"] > 1.15 * base
    return {
        "action": (f"Increase capacity around {peak['date']} (+{peak['value'] / base - 1:.0%})" if rise
                   else "Keep current capacity over the forecast period"),
        "justification": f"q90 peak at {peak['value']} on {peak['date']} against a recent mean of {base}.",
        "risk": "MOCK answer (no Mistral): fixed rule, no reasoning.",
        "confidence": "low",
    }


@observe(as_type="agent", name="agent-propose")
def propose(context, history, fc, bt=None):
    """Agent proposal + Langfuse trace_id, to pass back to record_decision()."""
    with propagate_attributes(**who()):
        facts = summarize(history, fc, bt)
        if mocked():
            result = _mock(facts)
        else:
            raw = _ask_mistral([
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": f"Business context: {context}\n\nFacts:\n{json.dumps(facts, ensure_ascii=False)}"},
            ])
            result = json.loads(raw)
    result["mocked"] = mocked()
    try:
        result["trace_id"] = get_client().get_current_trace_id()
    except Exception:
        result["trace_id"] = None
    return result


_langfuse_ok = False


def langfuse_ok():
    """Does Langfuse accept the keys? (sends are asynchronous and never fail at call time)
    Only a success is remembered: after a network blip the next call checks again."""
    global _langfuse_ok
    if not _langfuse_ok:
        try:
            _langfuse_ok = bool(get_client().auth_check())
        except Exception:
            _langfuse_ok = False
    return _langfuse_ok


def record_score(trace_id, name, value, comment=""):
    """A human rating: numeric score on the proposal's trace. Returns False if Langfuse is unreachable."""
    if not trace_id or not langfuse_ok():
        return False
    try:
        lf = get_client()
        lf.create_score(name=name, value=value, data_type="NUMERIC", trace_id=trace_id, comment=comment or None)
        lf.flush()
        return True
    except Exception:
        return False


def record_decision(trace_id, approved, comment="", name="human_validation"):
    """Human validation: boolean score on the proposal's trace. Returns False if Langfuse is unreachable."""
    if not trace_id or not langfuse_ok():
        return False
    try:
        lf = get_client()
        lf.create_score(name=name, value=1 if approved else 0, data_type="BOOLEAN",
                        trace_id=trace_id, comment=comment or None)
        lf.flush()
        return True
    except Exception:
        return False
