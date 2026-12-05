# Ahead of Time: Mistral x ClickHouse hackathon starter

Generic building blocks prepared before the event (no product code): load a time series into ClickHouse,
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

## Commands

- Check every building block: `python checks/check_all.py` (or `python checks/check_all.py mistral`)
- Mistral models the key can actually call: `python checks/models.py`
- Load the sample data (New York 311 daily requests) into ClickHouse: `python scripts/load_sample.py`
- Full chain on the command line: `python scripts/pipeline.py [series] [horizon]`
- Demo: `streamlit run app.py`; headless test: `python checks/test_app.py`
- Agent without Mistral (mock answer, shown as such in the UI): `MISTRAL_MOCK=1` (PowerShell: `$env:MISTRAL_MOCK = "1"`)

## SOC on-call agents (SSH logs)

- Run as a service (console plus harness loop): `python scripts/serve.py --fixture` (drop `--fixture` for
  ClickHouse). It processes new hours as they arrive, otherwise starts the replay window again; incidents and
  decisions are kept across restarts. Local only (localhost).
- Replay without the real data: `python scripts/replay.py --fixture --ticks 3` (synthetic series)
- Replay on ClickHouse (needs hourly `net:*` series and `ssh_events`): `python scripts/replay.py`
- Console: `streamlit run app.py`, tab "SOC console": start and stop the harness, watch each agent step,
  approve or reject incidents. The tab "Forecast lab" keeps data, backtest and forecast.
- Tokens: the agents always run on Mistral (`MISTRAL_MOCK=1` is only for tests and for machines without a key).
  Runs use low reasoning effort, a token budget (`--token-budget`, per 24 h as a service), a disk cache for identical requests, and
  skip the critic when the proposal is already `monitor`. `checks/models.py` and `checks/check_all.py` call Mistral.

A deterministic trigger runs first; then `hack/soc.py`: data and forecast agents (no LLM), orchestrator
(function calling), critic (can only downgrade), drafter. Actions: `monitor`, `rate_limit`, `block`. Nothing is
executed. Each incident is one Langfuse trace, with scores `critic_downgraded`, `escalation_correct` and
`human_validation`.

### Budgets (the log never ends)

A budget may cut the work, never the visibility: what is not analysed is listed in the console with its reason.

| Stage | Bound |
| --- | --- |
| Data read | last `SOC_HISTORY_HOURS` (504), only recently active networks |
| Triage | P1 possible compromise (accepted login after failures): always analysed. P2 forecast escalation. P3 over `SOC_MAX_FORECASTS` (50) per hour: listed |
| Tokens | `SOC_TOKEN_BUDGET` per 24 h, `SOC_P1_RESERVE` (20%) kept for P1 |
| Context per call | tool result 750, case file 400, critic and drafter 2000 (estimated tokens); evidence fields never trimmed |
| Reply | 6000 per call as a safety stop (reasoning included); a cut-off reply is an error and is not paid for twice |
| Memory | case file: last 3 incidents of the network with the analyst's decisions |

Recommended for the data side: a TTL on `ssh_events` (e.g. 30 days), hourly `series` kept longer.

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
