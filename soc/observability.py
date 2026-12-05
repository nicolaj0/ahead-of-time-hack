"""Observability (D): every Mistral call of the SOC agents goes through `chat`, which traces it in Langfuse with
tokens and cost, enforces the reply cap, and answers identical requests from a disk cache."""
import hashlib
import json
import os
import pathlib
import threading

from langfuse import get_client, observe

TOKENS = 0  # Mistral tokens spent by this process (cache hits cost nothing)
_TOKENS_LOCK = threading.Lock()  # soc.evals runs several incidents at once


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


@observe(as_type="generation", name="mistral", capture_input=False)
def chat(messages, tools=None, tool_choice=None, json_mode=True, usage=None, max_tokens=None, model=None):
    """One Mistral call, traced with tokens and cost. Returns the message; `usage` (a list) collects the figures.
    Identical requests are answered from a disk cache and cost nothing (SOC_CACHE=0 turns it off)."""
    try:
        from mistralai.client import Mistral  # SDK v3
    except ImportError:
        from mistralai import Mistral  # SDK v1/v2
    model = model or os.getenv("MISTRAL_MODEL", "mistral-large-latest")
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
    try:  # the trace shows the messages and settings as sent, not Python call arguments
        get_client().update_current_generation(input=messages, model=model, model_parameters={
            k: kwargs[k] for k in ("temperature", "max_tokens", "reasoning_effort") if k in kwargs})
    except Exception:
        pass
    cached = _cache_path(kwargs)
    saved = json.loads(cached.read_text(encoding="utf-8")) if cached and cached.exists() else None
    if saved and saved.get("cut_off"):  # this exact request hit its cap before: don't pay for it again
        raise RuntimeError(saved["cut_off"])
    if saved:
        if usage is not None:
            usage.append({"input": 0, "output": 0, "cost_usd": 0.0, "cached": True, "model": model})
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
    with _TOKENS_LOCK:
        TOKENS += tokens["input"] + tokens["output"]
    cost = cost_of(tokens["input"], tokens["output"])
    if usage is not None:
        usage.append({**tokens, "cost_usd": sum(cost.values()) if cost else None,
                      "model": getattr(r, "model", None) or model})
    try:
        # the model that answered, as the API names it: an alias such as mistral-large-latest is resolved here
        get_client().update_current_generation(model=getattr(r, "model", None) or model, usage_details=tokens,
                                               cost_details=cost, metadata={"requested_model": model})
    except Exception:
        pass
    if truncated:  # a cut-off answer must never pass for a decision
        try:  # keep what was written, so the trace shows why
            get_client().update_current_generation(output=reply, level="ERROR", status_message=error)
        except Exception:
            pass
        raise RuntimeError(error)
    return r.choices[0].message
