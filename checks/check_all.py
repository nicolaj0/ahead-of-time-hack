"""Checks each building block: python checks/check_all.py [mistral|clickhouse|langfuse|timestral]"""
import os
import sys
import time

from dotenv import load_dotenv

load_dotenv()


def need(key):
    """Required .env value; empty or unfilled template = KeyError."""
    v = os.getenv(key, "").strip()
    if not v or v.endswith("-") or v.startswith("xxxx"):
        raise KeyError(key)
    return v


def check_timestral():
    import numpy as np
    from timestral import TimestralForecaster

    name = os.getenv("TIMESTRAL_MODEL", "mistralai/Timestral-28M")
    f = TimestralForecaster.from_pretrained(name)
    # synthetic daily series: trend + weekly seasonality + noise
    t = np.arange(400)
    y = 100 + 0.1 * t + 15 * np.sin(2 * np.pi * t / 7) + np.random.default_rng(0).normal(0, 3, 400)
    train, test = y[:-28], y[-28:]
    t0 = time.time()
    fc = f.forecast(train, prediction_length=28)
    med = np.asarray(fc.median).reshape(-1)
    q10 = np.asarray(fc.quantile(0.1)).reshape(-1)
    q90 = np.asarray(fc.quantile(0.9)).reshape(-1)
    mae = np.abs(med - test).mean()
    naive = np.abs(train[-7:].repeat(4)[:28] - test).mean()  # repeats the last week
    cover = ((test >= q10) & (test <= q90)).mean()
    return (f"{name} in {time.time() - t0:.2f} s | 28-day backtest: MAE {mae:.2f} "
            f"vs naive {naive:.2f} | 80% coverage: {cover:.0%}")


def check_mistral():
    try:
        from mistralai.client import Mistral  # SDK v3
    except ImportError:
        from mistralai import Mistral  # SDK v1/v2

    c = Mistral(api_key=need("MISTRAL_API_KEY"))
    large = sorted(m.id for m in c.models.list().data if "large" in m.id)
    model = os.getenv("MISTRAL_MODEL", "mistral-large-latest")
    r = c.chat.complete(model=model, messages=[{"role": "user", "content": "Just answer: OK"}])
    content = r.choices[0].message.content
    if not isinstance(content, str):  # reasoning models: list of chunks, the answer is in the "text" ones
        content = "".join(getattr(c, "text", "") or "" for c in content if getattr(c, "type", "") == "text")
    return f"{model} answers \"{content.strip()}\" | large models: {large}"


def check_clickhouse():
    import clickhouse_connect

    c = clickhouse_connect.get_client(
        host=need("CLICKHOUSE_HOST"), port=int(os.getenv("CLICKHOUSE_PORT") or 8443), secure=True,
        username=os.getenv("CLICKHOUSE_USER", "default"),
        password=need("CLICKHOUSE_PASSWORD"),
    )
    return f"ClickHouse {c.command('SELECT version()')}"


def check_langfuse():
    from langfuse import get_client, observe, propagate_attributes

    def who():  # same as hack.agent.who(), without importing the package from checks/
        user = os.getenv("LANGFUSE_USER", "").strip()
        return {"user_id": user, "tags": [user]} if user else {}

    need("LANGFUSE_PUBLIC_KEY"), need("LANGFUSE_SECRET_KEY")
    lf = get_client()
    if not lf.auth_check():
        raise RuntimeError("Langfuse keys rejected")

    @observe(name="check-hackathon")
    def ping():
        with propagate_attributes(**who()):
            return "pong"

    ping()
    lf.flush()
    user = who().get("user_id")
    return f"auth OK, trace \"check-hackathon\" sent" + (f" as {user}" if user else " (LANGFUSE_USER not set)")


CHECKS = {"timestral": check_timestral, "mistral": check_mistral,
          "clickhouse": check_clickhouse, "langfuse": check_langfuse}

if __name__ == "__main__":
    wanted = sys.argv[1:] or list(CHECKS)
    failed = 0
    for name in wanted:
        try:
            print(f"[OK]  {name:10} {CHECKS[name]()}")
        except KeyError as e:
            failed += 1
            print(f"[--]  {name:10} missing variable in .env: {e}")
        except Exception as e:
            failed += 1
            print(f"[KO]  {name:10} {type(e).__name__}: {e}")
    sys.exit(1 if failed else 0)