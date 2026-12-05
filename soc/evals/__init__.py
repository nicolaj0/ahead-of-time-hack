"""Evals of the SOC flow on Langfuse datasets and experiments.

python -m soc.evals.dataset      freeze the eval items (ClickHouse -> Langfuse datasets)
python -m soc.evals.run          run the agent chain on them and score it
python -m soc.evals.judge --check   check that the LLM judge catches altered figures
python -m soc.evals.scenarios    forecast stage: do the simulated attacks reach the expected level?
"""
import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]


def out_dir():
    path = pathlib.Path(os.getenv("SOC_EVAL_DIR") or ROOT / "data" / "soc" / "evals")
    path.mkdir(parents=True, exist_ok=True)
    return path
