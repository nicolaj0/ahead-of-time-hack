"""Data: CSV -> ClickHouse (long format series / date / value), then read back as a pandas Series."""
import os

import pandas as pd
from dotenv import load_dotenv

load_dotenv()
TABLE = "series"


def client():
    import clickhouse_connect

    return clickhouse_connect.get_client(
        host=os.environ["CLICKHOUSE_HOST"], port=int(os.getenv("CLICKHOUSE_PORT", "8443")),
        secure=os.getenv("CLICKHOUSE_SECURE", "1") == "1",
        username=os.getenv("CLICKHOUSE_USER", "default"),
        password=os.environ["CLICKHOUSE_PASSWORD"],
    )


def ensure_table(c):
    # ReplacingMergeTree + FINAL: reloading a series overwrites points with the same date instead of duplicating them.
    c.command(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
        series LowCardinality(String), ts DateTime, value Float64
    ) ENGINE = ReplacingMergeTree ORDER BY (series, ts)""")


def load_frame(df, series, ts_col, value_col, c=None):
    """Load a DataFrame (one date column, one value column) under the name `series`. Returns the number of points."""
    out = pd.DataFrame({
        "series": series,
        "ts": pd.to_datetime(df[ts_col]).dt.tz_localize(None),
        "value": pd.to_numeric(df[value_col], errors="coerce"),
    }).dropna()
    c = c or client()
    ensure_table(c)
    c.insert_df(TABLE, out)
    return len(out)


def load_csv(path, series, ts_col, value_col, c=None):
    return load_frame(pd.read_csv(path), series, ts_col, value_col, c)


def list_series(c=None):
    c = c or client()
    ensure_table(c)
    return c.query_df(f"""SELECT series, count() AS points, min(ts) AS start, max(ts) AS end
                          FROM {TABLE} FINAL GROUP BY series ORDER BY series""")


def get_series(series, freq="D", c=None):
    """Regular series (date index, frequency `freq`); gaps become NaN, which Timestral handles."""
    c = c or client()
    df = c.query_df(f"SELECT ts, value FROM {TABLE} FINAL WHERE series = %(s)s ORDER BY ts",
                    parameters={"s": series})
    return series_from_frame(df, "ts", "value", freq)


def query_series(sql, freq="D", c=None, **params):
    """Series from any query returning two columns: ts, value (e.g. an aggregation over the starter kit data)."""
    c = c or client()
    df = c.query_df(sql, parameters=params or None)
    return series_from_frame(df, "ts", "value", freq)


def series_from_frame(df, ts_col, value_col, freq="D"):
    s = pd.Series(pd.to_numeric(df[value_col], errors="coerce").to_numpy(),
                  index=pd.to_datetime(df[ts_col]).dt.tz_localize(None), name=value_col)
    return s.groupby(level=0).sum(min_count=1).asfreq(freq)
