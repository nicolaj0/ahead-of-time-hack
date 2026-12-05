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

Counted per campaign (`python -m soc.campaigns`, read-only): the 207 windows overlap and form 19 escalation
episodes (consecutive at-risk hours of one network); false alarms are counted as episodes too (one page each).

| Rule | Episodes caught | Caught at the first at-risk hour | False-alarm episodes |
| --- | --- | --- | --- |
| Timestral median (`act`) | 12 / 19 | 9 / 19 | 16 |
| Timestral q90 (`watch`) | 13 / 19 | 13 / 19 | 65 |
| Persistence (baseline) | 14 / 19 | 13 / 19 | 104 |

The claim: the `act` rule pages the on-call 85% less often (16 false-alarm episodes vs 104), at the cost of
2 missed campaigns out of 19 and later warnings on 4; the `watch` level catches as early as persistence with
38% fewer false alarms. Threshold and rules were chosen while looking at this same held-out week: a fresh period
would be needed for a clean estimate.
Point accuracy is a tie (hourly MAE 5.10 vs 4.83 for persistence: bursty counts favour persistence), so we do
not claim better MAE. Timestral-209M and a log scale were tried and did not help.

## Agents (C) and observability (D)

```bash
python -m soc.agents.run --from "2018-01-03 03:00" --hours 4   # one pass over 4 forecast origins
python -m soc.serve                                            # console on :8501, the live loop and the harness
streamlit run app.py                                           # console only; start and stop the harness from it
python checks/test_soc.py                                      # offline test: synthetic data, no keys, no tokens
```

The console works on ClickHouse. For tests only: `--fixture` (or `SOC_FIXTURE=1` for the console) uses synthetic
data, shown as such, and `MISTRAL_MOCK=1` replaces the agents with fixed rules.

The sidebar, always open, switches between two views, shows what is going on (`soc/rail.py`), and opens two modals:
**New replay** (Agent replay) and **Simulate attack** (both views, off on synthetic data).

**On call** (default) reads B's live forecast. One network that needs a decision fills the panel: the agents'
recommendation with its reasons and its risk, the two other responses, or reject and escalate to the SOC lead. Under
it: the forecast, what stands out, what the backtest says about this kind of alert, and the run with its Langfuse
trace. The other networks at risk are listed and can be brought into the panel. The agents run once per network and
forecast, for every network at risk, by the live loop (below); the result is kept in `oncall.json` in the queue
directory. If they fail, nothing is recommended, and the failure is retried only when asked. Mock agents are used only with `MISTRAL_MOCK=1`. The look every view shares is in
`soc/look.py`; what only this screen needs is in `soc/oncall_view.py`.

The **live loop** (`soc/agents/watch.py`) is its own process, started and stopped from the sidebar (**Live loop**:
Start, Stop). Every 15 s it reads the board from ClickHouse and has the agents analyse each network that newly needs a
decision, one at a time, possible compromises first, within the token budget (`SOC_TOKEN_BUDGET`, with
`SOC_P1_RESERVE` kept for compromises). The screen announces a new risk and a recommendation that became ready. While
the loop is stopped the on-call screen reads nothing from ClickHouse and asks no agent: it shows the last board it
read, marked as paused, and decisions can still be recorded. `soc.serve` starts the loop with the console.

**Agent replay**: **Triage** (queue and the selected incident: figures, chart, three reasons, the rule, approve or
reject) and **Activity** (each agent step).

The harness (`soc/agents/run.py`) walks through the origins of `ssh_forecasts` hour by hour. It does not forecast:
the levels are B's. Each hour, in code:

| Priority | Rule | What happens |
| --- | --- | --- |
| P1 | accepted login in the last 6 h from a /24 with at least `SOC_P1_MIN_FAILED` (5) failed attempts in 24 h | agents first, ignoring the backlog limit, while the budget allows; never left at `monitor`; the ticket gives checks to run by hand |
| P2 | level `act`, campaign running | agents: `rate_limit` or `block` |
| watch | level `watch` | listed in the console, no agent, no approval needed |

On this log the P1 rule never fires in the replayed week: the 178 accepted logins look like lab users. Their real use here is the guardrail: a network with accepted logins is never proposed for `block`.

One incident (`soc/agents/pipeline.py`) is one Langfuse trace: orchestrator (function calling over the data and
forecast steps), critic (can only downgrade), drafter (the firewall rule itself comes from code). Each Mistral call
is a generation with the model that answered, its tokens and its cost (`MISTRAL_PRICE_INPUT` / `_OUTPUT`); the
console shows the cost of each incident. Scores on the trace:

- `escalation_happened`: the next 6 h really reached the threshold (B's definition).
- `escalation_correct`, our eval: the proposed action matched what followed (rate limit or block when the
  escalation happened, monitor when it did not). The harness prints the total, the Activity tab shows it.
  `act` alerts are right about 9 times in 10 on their own, so the agents only add to it by lowering a false alarm.
- `incident_completed`, `critic_downgraded`, and `human_validation` when the analyst approves or rejects.

A failed analysis gets `incident_completed` 0 and, when the outcome is known, `escalation_correct` 0. The on-call
screen records `human_agreed_with_proposal` (the analyst chose what was proposed). A live forecast has no actual yet,
so it gets no eval score. Nothing is executed, even after approval. Decisions
are also written to `soc_decisions`, our only table.

`rate_limit` gives a whole /24 about 10 new SSH connections an hour (not tested on a Linux host). One harness runs
at a time; no run erases incidents or decisions, and a replayed pass does not reopen what was analysed.

A full pass over the 164 origins with mock agents gives 190 `act` flags, 174 followed by an escalation and 16
false alarms: the same figures as `ssh_backtests`.

### Evals (`soc/evals`)

The scores above come from whatever the harness happened to run. To compare prompts or models, use the datasets:

```bash
python -m soc.evals.dataset                      # freeze the items: ClickHouse -> Langfuse datasets
python -m soc.evals.judge --check                # does the LLM judge catch altered figures? (Mistral)
python -m soc.evals.run --name baseline          # 3 repeats, cache off, about 3.5M tokens (--max-tokens, default 4M)
python -m soc.evals.run --name wiring --mock --repeats 1      # free: tests the wiring only
# the simulated scenarios through the whole flow, on a LOCAL ClickHouse:
python -m soc.evals.scenarios                    # level and triage per scenario, freezes the incidents
python -m soc.evals.run --name scenarios --dataset soc-scenario-incidents
python checks/test_evals.py                      # offline test, no keys
```

| Dataset | Content | What it answers |
|---|---|---|
| `soc-week` | all 16 `act` false alarms, 48 of 174 `act` escalations, all 13 `watch` escalations, 27 of 202 other `watch` cases | do the agents drop false alarms, and how many real escalations with them? |
| `soc-p1-fixture` | synthetic accepted logins | do the P1 guardrails hold? |
| `soc-scenario-incidents` | `escalation`, `backup_job` (benign), `fading`, `compromise` | is the final action one a person accepts? is the false positive seen? |

Each repeat is a dataset run. Run-level scores give precision, recall and false-alarm rate of the final action,
reweighted to the week, with a 95% interval, next to code-only baselines (`always_act`, `mock_rule`, `persistence`).
Per item: `escalation_correct`, `false_alarm`, `missed_escalation`, `completed`, `guardrail_ok`, `invalid_answer`,
`figures_grounded`, and two judge scores that the summary only reports after a passing `--check`.

Read the figures with care. The 174 escalations come from 8 networks and the 16 false alarms from 9, so cases are
not independent. The threshold was chosen on this same week. `watch` cases are never sent to the agents in
production. `backup_job` opens a P1 (accepted logins), and a P1 is never left at `monitor`: the chain can refuse the
block but cannot dismiss this false positive.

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

## Live demo: simulated attacks (`soc.simulate`)

The end of the real log is quiet (no `act` row). To show the whole chain reacting, inject a simulated attack after
the end of the log (from Jan 7 2018 18:00), then reset:

```bash
python -m soc.simulate escalation   # 203.0.113.0/24, ramps to ~500 attempts/h over 8 h -> act
python -m soc.simulate burst        # 198.51.100.0/24, one hour of 600 attempts then silence -> ok
python -m soc.simulate distributed  # 192.0.2.0/24, 40 IPs, ~10 attempts/h -> watch
python -m soc.simulate backup_job   # FALSE POSITIVE, 198.51.100.0/24: a backup job retries a stale password (one
                                    # host, user backup, ~80/h) while the admins log in -> act, P1, block refused
python -m soc.simulate fading       # 203.0.113.0/24, 500/h then -20 % an hour -> still act, rate limit not block
python -m soc.simulate compromise   # 192.0.2.0/24, 20 usernames at ~6/h, then an accepted password -> ok, but P1
python -m soc.simulate --reset      # remove every simulated line, back to the real log (checks the counts)
```

Each run (~5 s on CPU) appends real-format OpenSSH lines to `ssh_raw`, rebuilds `ssh_events` / `ssh_networks` /
`ssh_hourly` with the ingest SQL (the grid now ends at the last simulated hour), writes a new live forecast only
(`python -m soc.backtest --live-only`), and prints the injected network's row and the top 5 of `ssh_risk`.
Options: `--start "2018-01-07 18:00" --hours N --seed 1`.

What the mock agents do on each (`checks/test_scenarios.py`, local ClickHouse, seed 1):

| Scenario | Level (next 6 h median / q90) | Agents (mock) | Point of the demo |
|---|---|---|---|
| escalation | act (~10,000 / ~22,000) | P2, block | a real escalation: the forecast acts before the peak |
| burst | ok (0 / 8) | no incident | one loud hour is not a campaign |
| distributed | watch (78 / 140) | no incident, listed on watch | low and slow stays under the threshold |
| backup_job | act (451 / 511) | P1, proposed block, guardrail: rate limit | **false positive**: the volume says act, the /24 also has accepted logins, so block is refused; the on-call screen does not offer it |
| fading | act (222 / 542) | P2, rate limit | same network and level as escalation, but declining: no block |
| compromise | ok (27 / 54) | P1, rate limit, login checks | below every volume rule, an accepted login after failures is P1 and never left at monitor |

With Mistral instead of the mock, the critic can also downgrade (e.g. `fading` to monitor); the guardrails hold
whatever the models say.

**From the console** (`soc/demo_panel.py`, off on synthetic data), sidebar button **Simulate attack**, which opens the **Demo: simulated attack** modal:

On both views the modal asks what the agents do after the inject:

| Agents | Harness pass on the injected hour |
|---|---|
| Run the agents on it (default) | yes: an incident for `act` or a possible compromise |
| Run the agents even if it stays quiet | yes, and the simulated network gets a recommendation at `ok` or `watch` too |
| Only load the data | no (the **On call** view still analyses an `act` network by itself) |

1. Pick a scenario (escalation for an `act` row, backup_job for a false positive) and an agents option, click
   **Inject attack**. It stops the replay if one runs, injects (same work as the CLI, ~5 s), shows the network's level,
   runs the pass and stops it; the modal and the sidebar say what came of it, and the incident is in **Agent replay**,
   Triage. A network injected again after a Reset is analysed again. A replay that was stopped for the rebuild is then
   started again from its first hour. If a harness this console did not start (`soc.serve`) holds the queue, the panel
   says so and that harness picks the hour up at the end of its current pass.
2. While simulated lines are loaded, a **SIMULATED ATTACK LOADED** banner stays above the tabs, for every user of
   this ClickHouse service. One scenario at a time: Inject is disabled until Reset.
3. On any host other than `localhost`, both buttons stay disabled until you tick the shared-service checkbox
   (everyone using that service sees the simulated data).
4. **Click Reset after the demo** (or `python -m soc.simulate --reset`): the simulated lines stay until then, and
   the full backtest refuses to run while they are loaded.

`checks/test_demo_panel.py [escalation|backup_job|compromise|burst] [run|force|none]` runs these clicks headless on a
local ClickHouse only, and always resets. `checks/test_scenarios.py` injects every scenario in turn, runs the mock
agents on it as the harness triages it and checks the outcome in the table above (local ClickHouse only, always resets).

- Simulated lines are always identifiable: `line_no >= 100000000`, hostname `SIMLAB` instead of `LabSZ`, and
  simulated hosts only in the RFC 5737 documentation ranges (203.0.113.0/24, 198.51.100.0/24, 192.0.2.0/24). These
  networks are always selected and never take the place of a real one.
- **Never mixed with the evidence.** The simulator never runs the backtest and never writes `ssh_backtests`.
  **Do not run the full `python -m soc.backtest` while simulated data is loaded** (it refuses to): run
  `python -m soc.simulate --reset` first. The backtest results above are computed on the real log only.
- The harness reads the newest live forecast, like `ssh_risk`: with the service running, the injected network
  opens an incident at the end of the current pass (keep passes short for the demo: few hours, 1 s pace), unless
  the analyst backlog is full.
- While a scenario is loaded, the live forecast starts from the last simulated hour, so real networks are forecast
  after a few extra quiet hours and their levels can move slightly; `--reset` restores the original live forecast.

## Live honeypot (`soc.cowrie`)

A real SSH honeypot ([Cowrie](https://github.com/cowrie/cowrie)) runs on the demo machine, closed to the network;
we attack it by hand and the same pipeline as the simulator picks the attack up. **What it shows: detection and
triage** on live data (an accepted login after failed attempts is a P1 possible compromise, the agents propose,
the guardrail refuses `block`, a human decides). **Not prediction**: a few minutes from one source make one hourly
point, nothing for the forecast to extrapolate; prediction is shown by the backtest and the `escalation` scenario.

```bash
docker run -d --name cowrie -p 127.0.0.1:2222:2222 cowrie/cowrie:latest   # loopback only
python -m soc.cowrie --follow     # polls Cowrie every 2 s; feeds each new login attempt, rebuilds, live forecast
# other terminal: 3 x password 123456 (refused), again, then any other password (accepted, prompt root@svr04)
ssh -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null root@127.0.0.1
# On call: "Possible compromise: a login from 192.0.2.0/24 got through" within ~20 s (15 s page refresh)
python -m soc.cowrie --reset      # Ctrl+C the follower first; removes the Cowrie lines, checks the clean counts
docker rm -f -v cowrie            # the honeypot's own log holds the typed passwords: remove it after the demo
```

`python -m soc.cowrie` without `--follow` takes the events of the last 15 minutes in one shot (`--since N`).

How each Cowrie event becomes an OpenSSH line in `ssh_raw` (no SQL change, same path as the simulator):

- `cowrie.login.failed` -> `Failed password for [invalid user ]X from 192.0.2.250 port P ssh2` (only `root` is a
  valid account), `cowrie.login.success` -> `Accepted password for X ...`, `cowrie.session.closed` -> `Connection
  closed by ...`. The JSON log is read with `docker cp` (distroless image, the JSON is not on `docker logs`).
- **No password is read**: only `eventid`, `timestamp`, `session`, `src_port`, `username`. Cowrie writes the typed
  password in `password` and again in `message`; neither field is read, so none reaches ClickHouse.
- The source becomes `192.0.2.250` (RFC 5737, one of the simulated networks), the time is replayed on the demo hour
  (2018-01-07 18:00 + time since the first event: the syslog stamp has no year), hostname `COWRIE`, and
  `line_no >= 150000000` (inside the simulator's range, so `soc.simulate --reset` removes them too).
- It refuses to run while simulator lines are loaded or while 192.0.2.0/24 has other events (never together with
  `compromise`, same /24). `--reset` deletes only its own range, rebuilds and checks the clean counts. Like the
  simulator it writes a live forecast only: never the full backtest, never `ssh_backtests`.
- Do not type real credentials into the honeypot. Cowrie's default user base accepts almost anything: `root` with
  `123456` or `root` is refused, anything else is accepted.

**On ClickHouse Cloud** (the pitch machine): same env as the simulator (`.env` on the demo machine, read by
`hack.data`). The collector prints `writing to <host> (cloud|local)` and refuses any host but localhost without
`--yes`: `python -m soc.cowrie --follow --yes`, then `python -m soc.cowrie --reset --yes` right after the demo. It
rebuilds the shared `ssh_events` / `ssh_networks` / `ssh_hourly`: one person at a time, nobody else injecting.

`checks/test_cowrie.py` converts a fixture of Cowrie events (no real password, a sentinel checked absent from every
line), then on a LOCAL ClickHouse checks the parsed kinds, the refusal while simulated lines are loaded, the P1 for
192.0.2.0/24 with the mock agents (no block), and the reset (`--offline`: conversion only).
