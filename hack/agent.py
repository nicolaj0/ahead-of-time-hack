"""Agent: reads the forecast and proposes ONE action. It executes nothing: a human approves or rejects it,
and the decision is recorded in Langfuse on the same trace as the proposal."""
import functools
import hashlib
import json
import os
import pathlib

from langfuse import get_client, observe

SYSTEM = """You are a decision-support agent. You are given the recent history of a time series, a probabilistic
forecast (q10, median, q90) and the business context. Propose ONE concrete action, with dates and figures.
Rely on the quantiles (e.g. "90% chance of staying below X"), not only on the median.
You execute nothing: a human approves your proposal.
Answer only in JSON: {"action": str, "justification": str, "risk": str, "confidence": "low|medium|high"}"""


TOKENS = 0  # Mistral tokens spent by this process (cache hits cost nothing)


def mocked():
    """Mock mode: MISTRAL_MOCK=1, or no key. The UI shows it, so it is never mistaken for the real thing."""
    return os.getenv("MISTRAL_MOCK") == "1" or not os.getenv("MISTRAL_API_KEY")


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


def cost_of(input_tokens, output_tokens):
    """Cost in USD from MISTRAL_PRICE_INPUT / MISTRAL_PRICE_OUTPUT (per million tokens); None if not set."""
    pin, pout = os.getenv("MISTRAL_PRICE_INPUT"), os.getenv("MISTRAL_PRICE_OUTPUT")
    if not pin or not pout:
        return None
    return {"input": input_tokens * float(pin) / 1e6, "output": output_tokens * float(pout) / 1e6}


def _cache_path(request):
    if os.getenv("SOC_CACHE") == "0":
        return None
    root = pathlib.Path(os.getenv("SOC_CACHE_DIR") or pathlib.Path(__file__).resolve().parents[1] / "data" / "llm_cache")
    return root / (hashlib.sha256(json.dumps(request, sort_keys=True, default=str).encode()).hexdigest() + ".json")


def _message(saved):
    try:
        from mistralai.client.models import AssistantMessage  # SDK v3
    except ImportError:
        from mistralai.models import AssistantMessage  # SDK v1/v2
    return AssistantMessage.model_validate(saved)


@observe(as_type="generation", name="mistral")
def chat(messages, tools=None, tool_choice=None, json_mode=True, usage=None, max_tokens=None):
    """One Mistral call, traced with tokens and cost. Returns the message; `usage` (a list) collects the figures.
    Identical requests are answered from a disk cache and cost nothing (SOC_CACHE=0 turns it off)."""
    try:
        from mistralai.client import Mistral  # SDK v3
    except ImportError:
        from mistralai import Mistral  # SDK v1/v2
    model = os.getenv("MISTRAL_MODEL", "mistral-large-latest")
    kwargs = {"model": model, "messages": messages, "temperature": 0.2}
    if tools:
        kwargs.update(tools=tools, tool_choice=tool_choice or "auto")
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    if max_tokens:
        kwargs["max_tokens"] = max_tokens
    effort = os.getenv("MISTRAL_REASONING_EFFORT") or ("low" if "large-4" in model else None)
    if effort:  # reasoning tokens are most of the bill
        kwargs["reasoning_effort"] = effort
    cached = _cache_path(kwargs)
    saved = json.loads(cached.read_text(encoding="utf-8")) if cached and cached.exists() else None
    if saved and saved.get("cut_off"):  # this exact request hit its cap before: don't pay for it again
        raise RuntimeError(saved["cut_off"])
    if saved:
        if usage is not None:
            usage.append({"input": 0, "output": 0, "cost_usd": 0.0, "cached": True})
        try:
            get_client().update_current_generation(model=model, metadata={"cached": True},
                                                   usage_details={"input": 0, "output": 0})
        except Exception:
            pass
        return _message(saved)
    r = Mistral(api_key=os.environ["MISTRAL_API_KEY"]).chat.complete(**kwargs)
    truncated = getattr(r.choices[0], "finish_reason", None) in ("length", "model_length")
    reply = r.choices[0].message.model_dump(mode="json", exclude_none=True)
    error = (f"reply cut off at max_tokens={max_tokens} ({r.usage.completion_tokens} output tokens)"
             if truncated else None)
    if cached:
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_text(json.dumps({"cut_off": error} if truncated else reply), encoding="utf-8")
    tokens = {"input": r.usage.prompt_tokens, "output": r.usage.completion_tokens}
    global TOKENS
    TOKENS += tokens["input"] + tokens["output"]
    cost = cost_of(tokens["input"], tokens["output"])
    if usage is not None:
        usage.append({**tokens, "cost_usd": sum(cost.values()) if cost else None})
    try:
        get_client().update_current_generation(model=model, usage_details=tokens, cost_details=cost)
    except Exception:
        pass
    if truncated:  # a cut-off answer must never pass for a decision
        try:  # keep what was written, so the trace shows why
            get_client().update_current_generation(output=reply, level="ERROR", status_message=error)
        except Exception:
            pass
        raise RuntimeError(error)
    return r.choices[0].message


def text_of(message):
    """Text of a reply: a string, or the text parts when the model answers in chunks."""
    c = message.content
    return c if isinstance(c, str) else "".join(getattr(p, "text", "") for p in c or [])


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
    facts = summarize(history, fc, bt)
    if mocked():
        result = _mock(facts)
    else:
        reply = chat([
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Business context: {context}\n\nFacts:\n{json.dumps(facts, ensure_ascii=False)}"},
        ])
        result = json.loads(text_of(reply))
    result["mocked"] = mocked()
    try:
        result["trace_id"] = get_client().get_current_trace_id()
    except Exception:
        result["trace_id"] = None
    return result


@functools.lru_cache(maxsize=1)
def langfuse_ok():
    """Does Langfuse accept the keys? (sends are asynchronous and never fail at call time)"""
    try:
        return bool(get_client().auth_check())
    except Exception:
        return False


def record_decision(trace_id, approved, comment=""):
    """Human validation: boolean score on the proposal's trace. Returns False if Langfuse is unreachable."""
    if not trace_id or not langfuse_ok():
        return False
    try:
        lf = get_client()
        lf.create_score(name="human_validation", value=1 if approved else 0, data_type="BOOLEAN",
                        trace_id=trace_id, comment=comment or None)
        lf.flush()
        return True
    except Exception:
        return False
