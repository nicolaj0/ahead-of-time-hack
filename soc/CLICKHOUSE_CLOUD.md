# Publishing the SOC results in ClickHouse Cloud

Goal: the tables live in our Cloud service, the jury and the team open one dashboard, the agents read `ssh_risk`
with their own read-only credentials. About 1 h of clicking. Every step cites the ClickHouse doc it comes from;
lines marked **(not verified)** are things the docs did not confirm.

Files used: `soc/sql/dashboard.sql` (8 queries, tested), `soc/sql/readonly_user.sql` (role + user, tested).
Both were tested on a local ClickHouse 26.11 with the same tables, not on our Cloud service.

## 1. Load the data into Cloud (10 min, from your machine)

1. Cloud console: select the service, click **Connect**, choose **HTTPS**: the example `curl` shows the host,
   port 8443 and user `default`. The `default` password is shown once at service creation; a Service Admin can
   reset it in the service's **Settings**.
   [Connection details](https://clickhouse.com/docs/cloud/guides/sql-console/gather-connection-details),
   [default user](https://clickhouse.com/docs/cloud/security/manage-database-users)
2. If the service has an IP access list: service **Settings** > **Security** > **Add IPs** >
   *Allow access from specific locations* > **+ Add new IP** (your public IP) > **Save**.
   [IP access list](https://clickhouse.com/docs/cloud/security/setting-ip-filters)
3. In the repo, `.env`:
   ```
   CLICKHOUSE_HOST=<service-host>.germanywestcentral.azure.clickhouse.cloud
   CLICKHOUSE_PASSWORD=<default password>
   ```
   (port 8443 + TLS are the defaults of `hack/data.py`; no need for `CLICKHOUSE_PORT` / `CLICKHOUSE_SECURE`.)
4. Run, from the repo root:
   ```bash
   python -m soc.ingest      # ~10 s + download of the log (4.6 MB)
   python -m soc.backtest    # ~2 min on CPU; must print 207 at-risk windows, median 174 / 16, q90 187 / 218, persistence 182 / 107
   ```
5. Check in the SQL console: `SELECT level, count() FROM ssh_risk GROUP BY level`.

## 2. Save the queries in the SQL console (15 min)

For each of the 8 blocks of `soc/sql/dashboard.sql`:

1. SQL console > new query tab > paste the block > **Run**.
2. **Save** (next to Run, or `Ctrl+S`) > name it as the block's "Save as" line > **Save Query**.
   The chart title follows the query name.
3. Optional check: in the result pane, **Chart** > drag fields to the x and y axes as the block's header says,
   pick the chart type in the selector (10 types; Bar, Area, Line confirmed in the docs). Axis titles are under
   **Advanced**.

[SQL console: saving, sharing, charts](https://clickhouse.com/docs/cloud/get-started/sql-console)

## 3. Build the dashboard (20 min)

1. Left panel **Dashboards** > **New Dashboard** > name it `SOC on-call - Timestral`.
2. Add a visualization per saved query: title, select the saved query, chart type, x / y axes (from the query
   header), then position it. Suggested layout, top to bottom:
   - row 1: *Backtest scoreboard* (grouped bar) + *Backtest summary* (table) - the claim, first;
   - row 2: *Risk board* (table) + *Networks by risk level* (bar) - what the agents act on;
   - row 3: *Forecast vs actual, 58.242.83.0/24* (line) - the model at work;
   - row 4: *Hourly failed attempts, top 5 networks* (line), *Event kinds*, *Top usernames tried* (bars).
3. Optional filter: in query 6, replace `'58.242.83.0/24'` by `{network:String}`, run, save; then in the
   visualization settings choose the **filter** type for that parameter: it appears in the **Global** filters.

[Dashboards](https://clickhouse.com/docs/cloud/manage/dashboards)

**(not verified)** Whether the 10-type selector offers a horizontal bar or a single-number (KPI) chart; the docs
only name Bar, Area, Line and table. Use the closest type. Query 5 is in wide format (one column per network)
because the docs do not describe a "split series by column" option.

## 4. Share with the team and the jury (10 min)

1. Invite people: organization name > **Users and roles** > **Invite members** > emails + roles > **Send invites**.
   To change a role later: the user's row menu > **edit** > Roles > **Save changes**.
   [Manage cloud users](https://clickhouse.com/docs/products/cloud/guides/security/cloud-access-management/manage-cloud-users)
2. Roles to give: organization role **Member**; on our service, a service role (**Service reader**) and a SQL
   console role: **SQL console read only** for the jury (read-only access to the databases), **SQL console admin**
   for teammates who must write.
   [Console roles and permissions](https://clickhouse.com/docs/products/cloud/reference/security/console-roles)
3. Share each saved query: open it > **Share** > set the top line (all organization members with access to the
   service) to **Read-only access**, or add people one by one with **Add a team member**. Viewers need at least
   read-only access to every saved query behind the dashboard, otherwise its tiles stay empty.
   [SQL console sharing](https://clickhouse.com/docs/cloud/get-started/sql-console),
   [Dashboards: sharing](https://clickhouse.com/docs/cloud/manage/dashboards)

**(not verified)** Whether the dashboard itself has its own Share button, and the exact minimum role set for a
viewer to open it: the docs only say "share the underlying saved queries". Test it with one jury account before
17:30. There is no public (anonymous) link in the docs: viewers need a Cloud account invited to the organization.
Fallback for the demo: present from your own screen.

## 5. Optional: `ssh_risk` as an HTTPS endpoint for the agents (15 min)

The simplest path for the agents is a read-only database user (section 6) and `clickhouse_connect`, as today.
The endpoint is for an agent that should not hold database credentials.

1. Create an API key: console > **API Keys** > **New API Key** > name, expiration, role: organization **Member**
   with **Query Endpoints** access on our service. Copy the key ID and secret (shown once). The key can have its
   own IP allow list. [API keys](https://clickhouse.com/docs/cloud/manage/openapi)
2. Save a query `SOC - ssh_risk for agents`: `SELECT * FROM ssh_risk WHERE level != 'ok'`.
3. In that query: **Share** > **API Endpoint** > select the API key > database role **Read only** > CORS domains
   (leave empty for server-side agents) > the endpoint is created and the console shows a `curl` example.
4. Call it (placeholders, keep the secret out of the repo):
   ```bash
   curl 'https://console-api.clickhouse.cloud/.api/query-endpoints/<endpoint id>/run?format=JSONEachRow' \
     --user '<key id>:<key secret>' \
     -H 'x-clickhouse-endpoint-version: 2'
   ```
   One JSON object per line: `network`, `level`, `next_6h_median`, `next_6h_q90`, `last_6h`, ...
   Parameters, if you add `{name:Type}` to the query: `&param_<name>=<value>` in the URL.
   After the first call, a button next to **Share** opens the endpoint's monitoring.

[Query API endpoints](https://clickhouse.com/docs/cloud/get-started/query-endpoints)

## 6. Read-only database user for teammates and agents (5 min)

1. SQL console (as admin) > paste `soc/sql/readonly_user.sql` > replace `<password>` by a generated password
   (Cloud requires 12+ characters with upper case, lower case, digits and/or special characters) > **Run**.
   It creates the role `soc_reader` (SELECT on the 7 `ssh_*` objects, nothing else) and the user `soc_agent`.
   One user per person or agent: repeat the `CREATE USER` + `GRANT soc_reader` lines with another name.
2. The agents' `.env`: `CLICKHOUSE_HOST=<service host>`, `CLICKHOUSE_USER=soc_agent`,
   `CLICKHOUSE_PASSWORD=<password>`. Any write fails with `ACCESS_DENIED` (tested locally).
3. Send the password out of band (never in the repo or a file).

[Database users](https://clickhouse.com/docs/cloud/security/manage-database-users)

**(not verified)** Plain `CREATE USER ... IDENTIFIED WITH sha256_password BY` was tested on ClickHouse 26.11
locally; on Cloud the docs show `sha256_hash` (pre-hashed) instead. If Cloud refuses `sha256_password`, use
`IDENTIFIED WITH sha256_hash BY '<sha256 hex of the password>'`. No `ON CLUSTER` is used; the Cloud docs do not
mention it for `CREATE USER`.

## Checklist before 17:30

- [ ] `python -m soc.backtest` printed 207 / 174-16 / 187-218 / 182-107 on Cloud.
- [ ] 8 queries saved, dashboard laid out, scoreboard on top.
- [ ] Queries shared read-only; one invited account (not yours) opened the dashboard.
- [ ] `soc_agent` created; the agents run with it; no password in git.
