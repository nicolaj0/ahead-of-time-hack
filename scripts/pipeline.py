"""Full chain on the command line: ClickHouse -> backtest -> Timestral forecast -> agent proposal.
Usage: python scripts/pipeline.py [series] [horizon]   (default: nyc311 14)"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from hack import agent, data, forecast  # noqa: E402

name = sys.argv[1] if len(sys.argv) > 1 else "nyc311"
horizon = int(sys.argv[2]) if len(sys.argv) > 2 else 14

s = data.get_series(name)
print(f"1. Data     : {name}, {s.notna().sum()} points, {s.index[0]:%Y-%m-%d} -> {s.index[-1]:%Y-%m-%d}")

bt = forecast.backtest(s, horizon)
print(f"2. Backtest : last {horizon} days hidden from the model | MAE {bt['mae']:.0f} vs naive {bt['mae_naive']:.0f} "
      f"(gain {bt['gain']:+.0%}) | MAPE {bt['mape']:.1%} | q10-q90 coverage {bt['coverage_80']:.0%}")

fc = forecast.forecast(s, horizon)
print(f"3. Forecast : {fc.index[0]:%Y-%m-%d} -> {fc.index[-1]:%Y-%m-%d}, mean median {fc['median'].mean():.0f}, "
      f"q90 peak {fc['q90'].max():.0f} on {fc['q90'].idxmax():%Y-%m-%d}")

p = agent.propose("Municipal call center: how many agents should we schedule over the forecast period?", s, fc, bt)
print(f"4. Agent{' (MOCK)' if p['mocked'] else ''} : {p['action']}\n   why: {p['justification']}\n"
      f"   risk: {p['risk']} | confidence: {p['confidence']} | Langfuse trace: {p['trace_id']}")
print("5. Nothing is executed: human validation happens in the UI (streamlit run app.py).")
