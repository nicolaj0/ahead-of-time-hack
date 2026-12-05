"""A. Data: raw OpenSSH log -> ClickHouse, parsed in SQL, hourly series per source network.

Usage: python -m soc.ingest [--top 150]

Tables (all rebuilt on each run, so the script can be rerun safely):
  ssh_raw       one row per log line, untouched
  ssh_events    parsed line: ts, ip, network (/24), kind, attempts, user
  ssh_networks  one row per /24 network: totals, first and last seen, `selected` for the top N
  ssh_hourly    hourly series for the selected networks, every hour present (0 = no activity)
"""
import argparse
import io
import pathlib
import ssl
import tarfile
import urllib.request

from hack import data

URL = "https://zenodo.org/records/8196385/files/SSH.tar.gz?download=1"
RAW = pathlib.Path(__file__).resolve().parents[1] / "data" / "raw" / "SSH.log"

try:  # OS certificate store, like the browser (machine behind a proxy that inspects TLS)
    import truststore

    CTX = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
except ImportError:
    CTX = ssl.create_default_context()

DDL = [
    """CREATE TABLE IF NOT EXISTS ssh_raw (line_no UInt32, line String) ENGINE = MergeTree ORDER BY line_no""",
    """CREATE TABLE IF NOT EXISTS ssh_events (
        ts DateTime, ip String, network LowCardinality(String), kind LowCardinality(String),
        attempts UInt32, user String, line_no UInt32
    ) ENGINE = MergeTree ORDER BY (network, ts)""",
    """CREATE TABLE IF NOT EXISTS ssh_networks (
        network String, failed UInt64, invalid_users UInt64, accepted UInt64, ips UInt64,
        active_hours UInt64, first_seen DateTime, last_seen DateTime, selected UInt8
    ) ENGINE = MergeTree ORDER BY network""",
    """CREATE TABLE IF NOT EXISTS ssh_hourly (
        network LowCardinality(String), ts DateTime, failed UInt32, invalid_users UInt32,
        accepted UInt32, ips UInt32
    ) ENGINE = MergeTree ORDER BY (network, ts)""",
]

# RFC 5737 documentation ranges, used only by the attack simulator (soc.simulate).
SIMULATED_NETWORKS = "('203.0.113.0/24', '198.51.100.0/24', '192.0.2.0/24')"

# The log has no year: it runs from Dec 10 to Jan 7 (Loghub, LabSZ server), so December is 2017, January 2018.
# "message repeated 5 times: [ Failed password ...]" counts as 5 attempts.
PARSE = r"""
INSERT INTO ssh_events
WITH
    substring(line, 1, 15) AS stamp,
    parseDateTime(concat(if(startsWith(stamp, 'Dec'), '2017', '2018'), ' ', stamp), '%Y %b %e %H:%i:%s') AS t,
    extract(line, 'sshd\\[\\d+\\]: (.*)$') AS msg,
    extract(msg, '(\\d{1,3}\\.\\d{1,3}\\.\\d{1,3}\\.\\d{1,3})') AS ip_,
    multiIf(
        msg LIKE 'Accepted %', 'accepted',
        msg LIKE 'Failed % for invalid user %' OR msg LIKE 'message repeated % for invalid user %', 'failed_invalid_user',
        msg LIKE 'Failed %' OR msg LIKE 'message repeated % Failed %', 'failed_password',
        msg LIKE 'Invalid user %', 'invalid_user',
        msg LIKE '%POSSIBLE BREAK-IN ATTEMPT%', 'break_in_attempt',
        msg LIKE 'Received disconnect %' OR msg LIKE 'Connection closed %', 'disconnect',
        'other') AS kind_
SELECT
    t, ip_,
    concat(IPv4NumToString(bitAnd(IPv4StringToNum(ip_), 4294967040)), '/24'),
    kind_,
    if(msg LIKE 'message repeated %', toUInt32OrZero(extract(msg, 'repeated (\\d+) times')), 1),
    multiIf(kind_ = 'invalid_user', extract(msg, '^Invalid user (\\S*) from'),
            kind_ IN ('failed_password', 'failed_invalid_user', 'accepted'),
            extract(msg, ' for (?:invalid user )?(\\S*) from'), ''),
    line_no
FROM ssh_raw
WHERE ip_ != '' AND isIPv4String(ip_)
"""

NETWORKS = """
INSERT INTO ssh_networks
SELECT network,
       sumIf(attempts, kind IN ('failed_password', 'failed_invalid_user')) AS failed,
       countIf(kind = 'invalid_user') AS invalid_users,
       countIf(kind = 'accepted') AS accepted,
       uniqExact(ip) AS ips,
       uniqExactIf(toStartOfHour(ts), kind IN ('failed_password', 'failed_invalid_user')) AS active_hours,
       min(ts), max(ts),
       0
FROM ssh_events GROUP BY network
"""

# Every (network, hour) of the whole log for the selected networks, with zeros where nothing happened:
# a forecast model must see the quiet hours too.
HOURLY = """
INSERT INTO ssh_hourly
WITH assumeNotNull((SELECT toStartOfHour(min(ts)) FROM ssh_events)) AS t0,
     assumeNotNull((SELECT toStartOfHour(max(ts)) FROM ssh_events)) AS t1
SELECT g.network, g.ts,
       sumIf(e.attempts, e.kind IN ('failed_password', 'failed_invalid_user')),
       countIf(e.kind = 'invalid_user'),
       countIf(e.kind = 'accepted'),
       uniqExactIf(e.ip, e.ip != '')
FROM (
    SELECT network, t0 + toIntervalHour(number) AS ts
    FROM (SELECT network FROM ssh_networks WHERE selected) AS n
    CROSS JOIN numbers(toUInt64(dateDiff('hour', t0, t1) + 1)) AS h
) AS g
LEFT JOIN (SELECT network, toStartOfHour(ts) AS ts, ip, kind, attempts FROM ssh_events) AS e
    ON e.network = g.network AND e.ts = g.ts
GROUP BY g.network, g.ts
"""


def download():
    if RAW.exists():
        return
    RAW.parent.mkdir(parents=True, exist_ok=True)
    print("Downloading SSH.tar.gz from Zenodo (4.6 MB)...")
    with urllib.request.urlopen(URL, timeout=300, context=CTX) as r:
        blob = r.read()
    with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
        member = next(m for m in tar.getmembers() if m.name.endswith("SSH.log"))
        RAW.write_bytes(tar.extractfile(member).read())


def load_raw(c, batch=100_000):
    c.command("TRUNCATE TABLE ssh_raw")
    lines = RAW.read_text(encoding="utf-8", errors="replace").splitlines()
    for i in range(0, len(lines), batch):
        c.insert("ssh_raw", [[i + k + 1, s] for k, s in enumerate(lines[i:i + batch])],
                 column_names=["line_no", "line"])
    return len(lines)


def build(c, top):
    for table, sql in (("ssh_events", PARSE), ("ssh_networks", NETWORKS)):
        c.command(f"TRUNCATE TABLE {table}")
        c.command(sql)
    # selected = the `top` networks with the most failed attempts, among those active at least 3 distinct hours.
    # Simulated attackers (soc.simulate, RFC 5737 documentation ranges, never in the real log) are always selected
    # and never take the place of a real network: on real data this rule changes nothing.
    c.command(f"""ALTER TABLE ssh_networks UPDATE selected = 1 WHERE network IN (
        SELECT network FROM ssh_networks WHERE active_hours >= 3 AND network NOT IN {SIMULATED_NETWORKS}
        ORDER BY failed DESC LIMIT {int(top)}) OR network IN {SIMULATED_NETWORKS}
        SETTINGS mutations_sync = 2""")
    c.command("TRUNCATE TABLE ssh_hourly")
    c.command(HOURLY)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=150, help="number of source networks kept as series")
    args = ap.parse_args()
    download()
    c = data.client()
    for sql in DDL:
        c.command(sql)
    n = load_raw(c)
    print(f"ssh_raw      : {n} lines")
    build(c, args.top)
    q = lambda sql: c.query(sql).result_rows
    print("ssh_events   :", q("SELECT count(), min(ts), max(ts) FROM ssh_events")[0])
    print("  by kind    :", q("SELECT kind, sum(attempts) FROM ssh_events GROUP BY kind ORDER BY 2 DESC"))
    print("ssh_networks :", q("SELECT count(), sum(selected), sumIf(failed, selected) / sum(failed) FROM ssh_networks")[0],
          "(networks, selected, share of failed attempts covered)")
    print("ssh_hourly   :", q("SELECT uniqExact(network), count(), min(ts), max(ts) FROM ssh_hourly")[0])


if __name__ == "__main__":
    main()
