-- Read-only access to the SOC tables, for teammates and the agents (C/D).
-- Run as an admin (the `default` user, or the SQL console as a service admin). Replace every <...> placeholder;
-- never commit a real password.
--
-- A role holds the grants, one user per person or agent gets the role: to add someone, repeat step 2 only.
-- Tables are in the `default` database (where soc.ingest / soc.backtest create them). If you use another
-- database, replace `default.` everywhere.

-- 1. The role: SELECT only, on the ssh_* tables and the ssh_risk view.
--    ssh_risk is a normal view: it reads ssh_forecasts, ssh_backtests, ssh_hourly and ssh_networks with the
--    rights of the caller, so those tables must be readable too (they are, below).
CREATE ROLE IF NOT EXISTS soc_reader;

GRANT SELECT ON default.ssh_risk      TO soc_reader;
GRANT SELECT ON default.ssh_forecasts TO soc_reader;
GRANT SELECT ON default.ssh_backtests TO soc_reader;
GRANT SELECT ON default.ssh_hourly    TO soc_reader;
GRANT SELECT ON default.ssh_networks  TO soc_reader;
GRANT SELECT ON default.ssh_events    TO soc_reader;
GRANT SELECT ON default.ssh_raw       TO soc_reader;

-- 2. One user per person or agent. ClickHouse Cloud requires a password of at least 12 characters with upper
--    case, lower case, digits and/or special characters. sha256_password: the server stores only the hash.
--    (Cloud docs also show `IDENTIFIED WITH sha256_hash BY '<sha256 hex of the password>'`, so the admin never
--    sees the clear password.)
CREATE USER IF NOT EXISTS soc_agent
    IDENTIFIED WITH sha256_password BY '<password>'
    DEFAULT ROLE soc_reader;

GRANT soc_reader TO soc_agent;

-- 3. Check what the user can do (should list SELECT on the seven objects above, nothing else).
SHOW GRANTS FOR soc_reader;
SHOW GRANTS FOR soc_agent;

-- The agents connect like soc/ingest.py does, with CLICKHOUSE_USER=soc_agent and CLICKHOUSE_PASSWORD=<password>
-- in their .env. A write (INSERT, CREATE, DROP, TRUNCATE) fails with "Not enough privileges" (ACCESS_DENIED).
--
-- Optional, if the agents must record their decisions in their own table (README: C/D write e.g. soc_decisions):
--   GRANT INSERT, SELECT ON default.soc_decisions TO soc_agent;   -- after the table exists
--
-- To remove:
--   DROP USER IF EXISTS soc_agent;
--   DROP ROLE IF EXISTS soc_reader;
