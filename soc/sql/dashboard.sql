-- Demo dashboard queries for ClickHouse Cloud (SQL console -> save each query -> Dashboards).
-- One query per block. Save each under the name given in "Save as" (the chart title follows the query name).
-- All of them only read the ssh_* tables and the ssh_risk view built by `python -m soc.ingest` and
-- `python -m soc.backtest`. Tested on ClickHouse 26.11.
--
-- The Cloud console names its chart types in a selector (10 types; the docs show Bar, Area, Line and a table).
-- "Chart" below is what to pick; if a name differs in the selector, take the closest one.


-- =====================================================================================================
-- 1. Save as: SOC - Risk board (what the agents read)
-- Chart: Table.
-- One row per network the live forecast flags: act = median 6 h total >= threshold (block / rate limit),
-- watch = only q90 >= threshold (monitor). Empty result = nothing to act on right now.
-- =====================================================================================================
SELECT
    network,
    level,
    round(next_6h_median) AS next_6h_median,
    round(next_6h_q90)    AS next_6h_q90,
    last_6h,
    ips,
    invalid_users,
    accepted_logins,
    origin            AS forecast_from,
    threshold
FROM ssh_risk
WHERE level != 'ok'
ORDER BY level = 'act' DESC, next_6h_q90 DESC;


-- =====================================================================================================
-- 2. Save as: SOC - Networks by risk level
-- Chart: Bar. X axis: level. Y axis: networks.
-- How many followed networks are act / watch / ok in the latest live forecast.
-- =====================================================================================================
SELECT level, count() AS networks
FROM ssh_risk
GROUP BY level
ORDER BY indexOf(['act', 'watch', 'ok'], level);


-- =====================================================================================================
-- 3. Save as: SOC - Backtest scoreboard (caught vs false alarms)
-- Chart: Bar (grouped). X axis: rule. Y axis: caught, false_alarms (two numeric fields).
-- Latest backtest run, unpivoted: one row per alert rule. at_risk = number of at-risk windows (same on each row).
-- This is the claim: Timestral median catches about as many windows as persistence with far fewer false alarms.
-- =====================================================================================================
SELECT
    rule,
    caught,
    false_alarms,
    at_risk
FROM
(
    SELECT *
    FROM ssh_backtests
    ORDER BY created DESC
    LIMIT 1
)
ARRAY JOIN
    ['1. Timestral median (act)', '2. Timestral q90 (watch)', '3. Persistence (baseline)'] AS rule,
    [caught_median, caught_q90, caught_persistence]                                      AS caught,
    [false_alarms_median, false_alarms_q90, false_alarms_persistence]                    AS false_alarms
ORDER BY rule;


-- =====================================================================================================
-- 4. Save as: SOC - Backtest summary (latest run)
-- Chart: Table (or one KPI per column if the selector offers it).
-- Accuracy figures of the latest run: point accuracy is a tie with persistence, we do not claim better MAE.
-- =====================================================================================================
SELECT
    created,
    model,
    networks,
    origins,
    horizon         AS horizon_h,
    threshold,
    at_risk,
    round(mae, 2)             AS mae,
    round(mae_persistence, 2) AS mae_persistence,
    round(coverage_80 * 100)  AS q10_q90_coverage_pct
FROM ssh_backtests
ORDER BY created DESC
LIMIT 1;


-- =====================================================================================================
-- 5. Save as: SOC - Hourly failed attempts, top 5 networks
-- Chart: Line (or Area). X axis: ts. Y axis: the five network columns.
-- Wide format (one column per network) because the console chart takes several numeric Y fields; the docs
-- do not describe a "series by column" option. The five networks are the top 5 by failed attempts over the
-- whole log; the Loghub log is fixed, so they do not change between runs.
-- =====================================================================================================
SELECT
    ts,
    sumIf(failed, network = '59.63.188.0/24')  AS `59.63.188.0/24`,
    sumIf(failed, network = '58.242.83.0/24')  AS `58.242.83.0/24`,
    sumIf(failed, network = '218.65.30.0/24')  AS `218.65.30.0/24`,
    sumIf(failed, network = '182.100.67.0/24') AS `182.100.67.0/24`,
    sumIf(failed, network = '218.87.109.0/24') AS `218.87.109.0/24`
FROM ssh_hourly
WHERE network IN ('59.63.188.0/24', '58.242.83.0/24', '218.65.30.0/24', '182.100.67.0/24', '218.87.109.0/24')
GROUP BY ts
ORDER BY ts;


-- =====================================================================================================
-- 6. Save as: SOC - Forecast vs actual, 58.242.83.0/24 (backtest)
-- Chart: Line. X axis: ts. Y axis: actual, median, q10, q90, persistence.
-- Latest backtest run, held-out week. For each hour, the forecast made closest before it (smallest step):
-- what the model said vs what happened. 58.242.83.0/24 is the busiest network of the held-out week.
-- To make it a dashboard filter, replace the literal by a query parameter: network = {network:String}
-- (then pick the "filter" type for it in the visualization settings).
-- =====================================================================================================
SELECT
    ts,
    argMin(actual, step)                AS actual,
    round(argMin(median, step), 1)      AS median,
    round(argMin(q10, step), 1)         AS q10,
    round(argMin(q90, step), 1)         AS q90,
    argMin(persistence, step)           AS persistence
FROM ssh_forecasts
WHERE kind = 'backtest'
  AND run_id = (SELECT argMax(run_id, created) FROM ssh_forecasts WHERE kind = 'backtest')
  AND network = '58.242.83.0/24'
GROUP BY ts
ORDER BY ts;


-- =====================================================================================================
-- 7. Save as: SOC - Event kinds
-- Chart: Bar (horizontal if offered). X axis: kind. Y axis: attempts.
-- Parsed log lines with an IP, by kind. attempts counts "message repeated N times" as N.
-- =====================================================================================================
SELECT
    kind,
    sum(attempts) AS attempts,
    count()       AS log_lines
FROM ssh_events
GROUP BY kind
ORDER BY attempts DESC;


-- =====================================================================================================
-- 8. Save as: SOC - Top usernames tried
-- Chart: Bar. X axis: user. Y axis: attempts.
-- Usernames in failed and invalid-user attempts (what the attackers guess), with how many networks tried each.
-- =====================================================================================================
SELECT
    user,
    sum(attempts)         AS attempts,
    uniqExact(network)    AS networks
FROM ssh_events
WHERE kind IN ('failed_password', 'failed_invalid_user', 'invalid_user')
  AND user != ''
GROUP BY user
ORDER BY attempts DESC
LIMIT 20;
