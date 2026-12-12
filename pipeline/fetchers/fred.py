"""FRED (Federal Reserve Bank of St. Louis).

Uses the official FRED API when a free key is set in FRED_API_KEY (a GitHub
secret). The keyless CSV download is only a fallback: FRED tends to stall
requests to it from cloud servers such as GitHub's.
"""
import io
import os

import pandas as pd

from pipeline.core import fetcher, http_get

FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"
FRED_API = "https://api.stlouisfed.org/fred/series/observations"


def read_fred_csv(text: str) -> pd.DataFrame:
    """Parse a fredgraph CSV. The date column has been called DATE and
    observation_date over the years, so go by position, not name."""
    raw = pd.read_csv(io.StringIO(text), na_values=["."])
    raw.columns = ["date", "value"]
    raw["date"] = pd.to_datetime(raw["date"])
    return raw.dropna()


def read_fred_json(payload: dict) -> pd.DataFrame:
    """Parse the FRED API's observations response. Missing values are '.'."""
    df = pd.DataFrame(payload["observations"])[["date", "value"]]
    df["date"] = pd.to_datetime(df["date"])
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    return df.dropna()


def get_fred_series(series_id: str) -> pd.DataFrame:
    key = os.environ.get("FRED_API_KEY")
    if key:
        r = http_get(FRED_API, params={"series_id": series_id, "api_key": key,
                                       "file_type": "json"}, timeout=30)
        return read_fred_json(r.json())
    r = http_get(FRED_CSV, params={"id": series_id}, timeout=30, retries=2)
    return read_fred_csv(r.text)


@fetcher("fred")
def fetch_fred(params: dict, signal: dict) -> pd.DataFrame:
    """One FRED series, as published."""
    return get_fred_series(params["series_id"])


@fetcher("fred_divergence")
def fetch_fred_divergence(params: dict, signal: dict) -> pd.DataFrame:
    """YoY growth of the summed numerator series minus YoY growth of the summed
    denominator series, quarterly. Monthly series are averaged to quarters."""

    def quarterly_sum(ids):
        parts = []
        for sid in ids:
            s = get_fred_series(sid).set_index("date")["value"]
            parts.append(s.resample("QS").mean())
        return pd.concat(parts, axis=1).dropna().sum(axis=1)

    num = quarterly_sum(params["numerator"])
    den = quarterly_sum(params["denominator"])
    growth = pd.concat(
        [num.pct_change(4, fill_method=None) * 100,
         den.pct_change(4, fill_method=None) * 100], axis=1
    ).dropna()
    out = (growth.iloc[:, 0] - growth.iloc[:, 1]).rename("value")
    return out.reset_index().rename(columns={"index": "date"})


@fetcher("fred_spread")
def fetch_fred_spread(params: dict, signal: dict) -> pd.DataFrame:
    """Series `a` minus series `b` (e.g. young graduates' unemployment rate
    minus everyone's). For monthly data that isn't seasonally adjusted, set
    `deseasonalize: true` to remove each calendar month's average gap, so the
    May-June graduation spike doesn't read as a signal. `smooth` averages
    the result over that many months."""
    a = get_fred_series(params["a"]).set_index("date")["value"]
    b = get_fred_series(params["b"]).set_index("date")["value"]
    gap = (a - b).dropna()
    if params.get("deseasonalize"):
        month_mean = gap.groupby(gap.index.month).transform("mean")
        gap = gap - month_mean + gap.mean()
    smooth = int(params.get("smooth", 1))
    if smooth > 1:
        gap = gap.rolling(smooth).mean().dropna()
    return gap.rename("value").rename_axis("date").reset_index()
