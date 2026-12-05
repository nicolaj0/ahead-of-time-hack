# Doubled SSH dataset (A: data)

Drop-in for `soc/ingest.py`: no code change needed.

```bash
gunzip -c SSH_combined.log.gz > data/raw/SSH.log   # ingest skips the Zenodo download when this file exists
python -m soc.ingest --top 300                     # 300, not 150: otherwise synthetic networks replace real ones
python -m soc.backtest
```

## The one big table: `ssh_dataset_hourly.csv` (202,464 rows, 16 MB)

One row per (network, hour): 296 networks (147 real + 149 synthetic) x 684 hours, zeros included. Same columns
as `ssh_hourly` plus enrichments and labels, loadable as is into ClickHouse
(`INSERT INTO ... FROM INFILE 'ssh_dataset_hourly.csv' FORMAT CSVWithNames`).

| Column | Meaning |
| --- | --- |
| `network`, `source`, `server` | /24, `real` or `synthetic`, `LabSZ` or `LabSZ2` |
| `ts` | hour, in the ingest's 2017-2018 labelling |
| `failed`, `invalid_users`, `accepted`, `ips` | as in `ssh_hourly` |
| `hour_of_day`, `day_of_week`, `is_holiday` | calendar, weekday from the real date (Dec 2016 to Jan 2017) |
| `dshield_port22_records`, `dshield_port22_sources` | real worldwide SSH scanning that day (SANS ISC DShield) |
| `failed_next_6h` | target: failed attempts in the 6 h after `ts` (-1 at the end of the log) |
| `held_out_week` | 0 = the README's week, 1 to 3 = earlier fresh weeks, -1 = never an origin |
| `at_risk`, `campaign_id` | label, as in `soc/backtest.py` / `soc/campaigns.py`, with `ts` = the origin |

## What is in it

| File | Content |
| --- | --- |
| `SSH_combined.log.gz` | 1,310,294 lines: real Loghub LabSZ (655k) + synthetic second server LabSZ2 (655k) |
| `networks_map.csv` | every /24 → `real` or `synthetic`, its source network and time shift: split backtest scores by source |
| `dshield_ports_daily.csv` | real SANS ISC DShield daily activity: port 22 from 2016 to 2026, ports 2222 and 23 around the log dates |
| `augment_ssh.py` | how LabSZ2 is built: `python augment_ssh.py SSH.log SSH_synth.log networks_map.csv` |

LabSZ2: each real attacking /24 is remapped to a new /24 and its campaign shifted **forward** by 0 to 72 h, kept
inside the log's date range. It only replays campaigns already seen, so nothing leaks from the future.

## Checked (same at-risk definition as `soc/backtest.py`, replayed locally)

| | Series | At-risk windows |
| --- | --- | --- |
| Real only, `--top 150` | 147 | 207 (matches the README) |
| Doubled, `--top 300` | 296 (147 real + 149 synthetic) | 416 (207 real + 209 synthetic) |

Local replay of the Timestral-28M backtest on the real data gives the same numbers as the README:
174 caught / 16 false alarms vs 182 / 107 for persistence.

## More labels: 3 fresh held-out weeks (`labels_at_risk.csv`)

`soc/README.md` says the threshold was tuned on the last week, so "a fresh period would be needed". Timestral is
zero-shot (never trained on this log), so the 3 earlier weeks are valid held-out weeks too: each origin is forecast
from the hours before it only. `labels_at_risk.csv` lists every at-risk (network, origin) with its `campaign_id`,
same definition as `soc/backtest.py` / `soc/campaigns.py` (origins in the ingest's 2017-2018 labelling).

| Held-out week | Real windows / campaigns | Synthetic windows / campaigns |
| --- | --- | --- |
| 0 (Dec 31 to Jan 7, the README's week) | 207 / 19 | 209 / 19 |
| 1 (Dec 24 to Dec 31) | 21 / 5 | 15 / 5 |
| 2 (Dec 17 to Dec 24) | 16 / 4 | 31 / 8 |
| 3 (Dec 10 to Dec 17, short history) | 38 / 13 | 34 / 11 |
| **Total** | **282 / 41** | **289 / 43** |

Real campaigns go from 19 to 41, and weeks 1 to 3 were never used to pick the threshold. To score them:
`python -m soc.backtest --held-out-days 28` stores forecasts for all four weeks, then split by origin date.
Rebuild the labels: `cd scripts && python build_labels.py SSH_combined.log labels_at_risk.csv --top 300`.

## Fresh-week backtest (Timestral-28M, same rules, threshold 100, local replay of `soc/backtest.py`)

Counted per campaign as in `soc/campaigns.py`. `act` = Timestral median rule; FA = false-alarm episodes.

| Held-out | Campaigns | `act` caught | `act` FA | Persistence caught | Persistence FA |
| --- | --- | --- | --- | --- | --- |
| Week 0, real (README) | 19 | 12 | 16 | 14 | 104 |
| **Weeks 1-3, real (fresh)** | **22** | **11** | **27** | **17** | **147** |
| All 4 weeks, real | 41 | 23 | 43 | 31 | 251 |
| Weeks 1-3, real + synthetic | 46 | 26 | 50 | 37 | 299 |

- **Holds out of sample:** false-alarm episodes drop by about 82% vs persistence on every fresh period
  (27 vs 147 real, 50 vs 299 with synthetic), close to the 85% of week 0.
- **Does not hold as well:** detection. On the fresh real weeks `act` catches 11/22 campaigns vs 17/22 for
  persistence (week 2: 0/4, small campaigns that never cross the median). The gap is wider than on week 0.
- Suggested pitch: "Across 4 weeks and 41 real campaigns, 83% fewer false-alarm pages than persistence (43 vs 251);
  the price is missed campaigns (23/41 vs 31/41), so `act` pages and `watch` keeps the rest in view."

## Honesty notes for the pitch

- Keep the **real-only** score as the headline. Synthetic networks replay real campaigns, so they are a robustness
  check, not independent evidence.
- DShield dates are real (Dec 2016 to Jan 2017); `ingest.py` labels the log as 2017-2018.
- Source: Loghub (cite the Loghub papers on the slide) and SANS ISC DShield API.
