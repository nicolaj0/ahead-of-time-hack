"""Sample data: daily requests to New York's 311 line (NYC Open Data), loaded into ClickHouse
as the series "nyc311". Usage: python scripts/load_sample.py"""
import pathlib
import ssl
import sys
import urllib.parse
import urllib.request

import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from hack import data  # noqa: E402

try:  # OS certificate store, like the browser (machine behind a proxy or an antivirus that inspects TLS)
    import truststore

    CTX = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
except ImportError:
    CTX = ssl.create_default_context()

RAW = pathlib.Path(__file__).resolve().parents[1] / "data" / "raw" / "nyc311_daily.csv"
URL = "https://data.cityofnewyork.us/resource/erm2-nwe9.csv?" + urllib.parse.urlencode({
    "$select": "date_trunc_ymd(created_date) AS day, count(*) AS n",
    "$where": "created_date >= '2025-06-01T00:00:00'",
    "$group": "day", "$order": "day", "$limit": "5000",
})

if not RAW.exists():
    RAW.parent.mkdir(parents=True, exist_ok=True)
    print("Downloading (server-side aggregation, up to 4 min)...")
    with urllib.request.urlopen(URL, timeout=300, context=CTX) as r:
        RAW.write_bytes(r.read())

df = pd.read_csv(RAW)
# the last day is often partial (current day): drop it if abnormally low
if df["n"].iloc[-1] < 0.5 * df["n"].median():
    df = df.iloc[:-1]
n = data.load_frame(df, "nyc311", "day", "n")
print(f"{n} days loaded into ClickHouse (series nyc311, table {data.TABLE})")
print(data.list_series().to_string(index=False))
