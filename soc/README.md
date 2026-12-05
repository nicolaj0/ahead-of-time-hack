# SOC on-call agent: data (A) and forecast (B)

On real SSH logs (Loghub OpenSSH, 655k lines, Dec 10 to Jan 7, one server), we forecast how each attacking
network escalates over the next 6 hours. The agents (C) read the forecast and propose a response from a closed
list; a human approves. We forecast the escalation of a campaign that has started; we do not claim to predict
when an attack begins.

## Run

From the repo root, with `.env` filled in:

```bash
python -m soc.ingest      # A: download the log, load it, parse it in SQL, build hourly series (~10 s)
python -m soc.backtest    # B: 7-day hourly backtest + live forecast, everything stored (~2 min on CPU)
```

Both rebuild what they own and can be rerun. `--top 150` (ingest) sets how many networks become series;
`--threshold 100 --horizon 6 --held-out-days 7 --every 1` (backtest) are the defaults.

## Tables: the contract between A/B and C/D

| Table | Owner | One row per | Main columns |
| --- | --- | --- | --- |
| `ssh_raw` | A | log line | `line_no`, `line` (untouched) |
| `ssh_events` | A | parsed line with an IP | `ts`, `ip`, `network` (/24), `kind`, `attempts`, `user` |
| `ssh_networks` | A | /24 network | `failed`, `invalid_users`, `accepted`, `ips`, `active_hours`, `first_seen`, `last_seen`, `selected` |
| `ssh_hourly` | A | (network, hour), zeros included | `failed`, `invalid_users`, `accepted`, `ips` |
| `ssh_forecasts` | B | (run, network, origin, step) | `kind` (backtest / live), `q10`, `median`, `q90`, `persistence`, `actual` |
| `ssh_backtests` | B | backtest run | MAE vs persistence, coverage, caught / false alarms per rule |
| **`ssh_risk`** | B | network, latest live forecast | **`level`** (act / watch / ok), `next_6h_median`, `next_6h_q90`, `last_6h`, `ips`, `invalid_users`, `accepted_logins`, `run_id` |

`kind` in `ssh_events`: `failed_password`, `failed_invalid_user`, `invalid_user`, `break_in_attempt`,
`disconnect`, `accepted`, `other`. "message repeated 5 times: [Failed password ...]" counts as 5 `attempts`.
The log has no year: December is 2017, January 2018. Times are UTC.

**What the agents read: `SELECT * FROM ssh_risk WHERE level != 'ok'`.** Suggested mapping to the closed action
list: `act` (median total over the threshold) -> rate limit or block; `watch` (only q90 over it) -> monitor.
For evidence, the agents can query `ssh_events` for that network (users tried, IPs, `accepted` logins).
C and D never write to A/B tables; they write their own (e.g. `soc_decisions`).

## Backtest results (Timestral-28M, 147 networks, 163 hourly origins over the last 7 days, 6 h ahead)

An at-risk window is (network, origin) where the campaign is already running (attempts in the 6 h before) and
the next 6 h total at least 100 failed attempts: 207 windows.

| Rule | Caught | False alarms |
| --- | --- | --- |
| Timestral median >= threshold (`act`) | 174 | 16 |
| Timestral q90 >= threshold (`watch`) | 187 | 218 |
| Persistence, last hour x 6 (baseline) | 182 | 107 |

The `act` rule catches nearly as many windows as persistence with 85% fewer false alarms: that is the claim.
Point accuracy is a tie (hourly MAE 5.10 vs 4.83 for persistence: bursty counts favour persistence), so we do
not claim better MAE. Timestral-209M and a log scale were tried and did not help.

## Agents (C) and observability (D)

```bash
python -m soc.agents.run --from "2018-01-03 03:00" --hours 4   # one pass over 4 forecast origins
python -m soc.serve                                            # console on :8501 + the harness as a service
streamlit run app.py                                           # console only; start and stop the harness from it
python checks/test_soc.py                                      # offline test: synthetic data, no keys, no tokens
```

The console works on ClickHouse. For tests only: `--fixture` (or `SOC_FIXTURE=1` for the console) uses synthetic
data, shown as such, and `MISTRAL_MOCK=1` replaces the agents with fixed rules.

Tabs: **Triage** (queue and the selected incident: figures, chart, three reasons, the rule, approve or reject),
**Activity** (each agent step), **Forecast lab**.

The harness (`soc/agents/run.py`) walks through the origins of `ssh_forecasts` hour by hour. It does not forecast:
the levels are B's. Each hour, in code:

| Priority | Rule | What happens |
| --- | --- | --- |
| P1 | accepted login in the last 6 h from a /24 with at least `SOC_P1_MIN_FAILED` (5) failed attempts in 24 h | agents first, ignoring the backlog limit, while the budget allows; never left at `monitor`; the ticket gives checks to run by hand |
| P2 | level `act`, campaign running | agents: `rate_limit` or `block` |
| watch | level `watch` | listed in the console, no agent, no approval needed |

On this log the P1 rule never fires in the replayed week: the 178 accepted logins look like lab users. Their real use here is the guardrail: a network with accepted logins is never proposed for `block`.

One incident (`soc/agents/pipeline.py`) is one Langfuse trace: orchestrator (function calling over the data and
forecast steps), critic (can only downgrade), drafter (the firewall rule itself comes from code). Scores:
`escalation_correct` (the next 6 h really reached the threshold, B's definition), `critic_downgraded`,
`human_validation`. Nothing is executed, even after approval. Decisions are also written to `soc_decisions`,
our only table.

`rate_limit` gives a whole /24 about 10 new SSH connections an hour (not tested on a Linux host). One harness runs
at a time; no run erases incidents or decisions, and a replayed pass does not reopen what was analysed.

A full pass over the 164 origins with mock agents gives 190 `act` flags, 174 followed by an escalation and 16
false alarms: the same figures as `ssh_backtests`.

### Budgets (the log never ends)

A budget may cut the work, never the visibility: what is not analysed is listed in the console with its reason.

| Stage | Bound |
| --- | --- |
| Data read | per hour: that origin's forecasts, 24 h of events per incident, 72 h of history per ticket |
| Tokens | `SOC_TOKEN_BUDGET` per 24 h; an incident starts only if `SOC_INCIDENT_TOKENS` (10000, or the largest seen) still fits, `SOC_P1_RESERVE` (20%) kept for P1. An estimate, not a hard cap on a running incident |
| Analyst backlog | no new P2 incident while `--max-incidents` are waiting for a decision |
| Context per call | tool result 750, case file 400, critic and drafter 2000 (estimated tokens); evidence fields never trimmed |
| Reply | 6000 tokens per call as a safety stop (reasoning included); a cut-off reply is an error, not paid for twice |
| Memory | case file: the last 3 incidents of the network with the analyst's decisions |

