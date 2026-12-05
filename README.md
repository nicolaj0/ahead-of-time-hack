# Ahead of Time: Mistral x ClickHouse hackathon starter

`hack/`, `checks/` and `scripts/load_sample.py` are generic building blocks prepared before the event (no product
code). The project itself, `soc/` (SOC on-call agent: data, forecast, backtest, attack simulator), was built on the
day. The building blocks: load a time series into ClickHouse,
forecast it with [Timestral](https://github.com/mistralai/timestral), backtest the forecast on data the model
has never seen, let a Mistral agent propose one action, and have a human approve or reject it, with every run
traced in Langfuse.

Hackathon rules this skeleton makes visible: Timestral forecasts, the agent (Mistral Large) decides, every run
is traced in Langfuse, a backtest on unseen data, nothing touches the real world without human validation.

## Setup (Windows, macOS, Linux)

Requires [uv](https://docs.astral.sh/uv/getting-started/installation/) and git.

```bash
git clone https://github.com/nicolaj0/ahead-of-time-hack.git
cd ahead-of-time-hack
uv venv --python 3.12
# torch on CPU first (much smaller download than the default CUDA build)
uv pip install torch --index-url https://download.pytorch.org/whl/cpu
uv pip install -r requirements.txt
cp .env.example .env        # then fill in the keys (never commit .env)
```

Activate the environment with `source .venv/bin/activate` (macOS/Linux) or `.\.venv\Scripts\Activate.ps1`
(Windows PowerShell). The Timestral weights (28M and 209M) download from Hugging Face on first use.

Where the keys come from:

| Variable | Where |
| --- | --- |
| `MISTRAL_API_KEY` | console.mistral.ai, API Keys |
| `CLICKHOUSE_HOST`, `CLICKHOUSE_PASSWORD` | clickhouse.cloud, your service, Connect, HTTPS |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | cloud.langfuse.com, project Settings, API Keys |
| `LANGFUSE_USER` | your own name: set as user_id and tag on each trace, to tell whose trace is whose |

## Commands

- Check every building block: `python checks/check_all.py` (or `python checks/check_all.py mistral`)
- Mistral models the key can actually call: `python checks/models.py`
- Load the sample data (New York 311 daily requests) into ClickHouse: `python scripts/load_sample.py`
- Full chain on the command line: `python scripts/pipeline.py [series] [horizon]`
- Demo: `streamlit run app.py`; headless test: `python checks/test_app.py`
- Agent without Mistral (mock answer, shown as such in the UI): `MISTRAL_MOCK=1` (PowerShell: `$env:MISTRAL_MOCK = "1"`)

## Project: SOC on-call agent (`soc/`)

Forecast the escalation of SSH attack campaigns per network, then agents propose a response and a human
approves. Data and forecast: see [soc/README.md](soc/README.md) (tables, commands, backtest results).

## Building blocks (`hack/`)

| Module | Role |
| --- | --- |
| `data.py` | `load_frame` / `load_csv`: a (date, value) DataFrame into the `series` table; `get_series`: read back as a regular series; `query_series(sql)`: any query returning `ts, value` |
| `forecast.py` | `forecast(s, horizon)`: q10 / median / q90; `backtest(s, horizon)`: MAE, MAPE, gain over a naive model, band coverage |
| `agent.py` | `propose(context, history, forecast, backtest)`: one action as JSON, traced in Langfuse; `record_decision(trace_id, approved)`: the human validation, as a score on the same trace |

Plugging in a new dataset: `data.load_csv("file.csv", "my_series", "date_column", "value_column")`, then pick
`my_series` in the demo sidebar. The demo reads every series as daily data.

On the sample data (550 days of NYC 311 requests, 14-day horizon), the 28M model beats the naive
"repeat last week" baseline by about 50% MAE, and about 86% of the hidden actuals fall inside the q10-q90 band.

Plan for the day: 11:00-13:00 minimal end-to-end chain; 14:00-15:30 backtest and UI; 15:30 freeze, demo script,
backup video; 17:30 demo.

## License

MIT, see [LICENSE](LICENSE).
