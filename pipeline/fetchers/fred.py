"""FRED (Federal Reserve Bank of St. Louis). Uses the public CSV download,
which needs no API key."""
import io

import pandas as pd

from pipeline.core import fetcher, http_get

FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"


def read_fred_csv(text: str) -> pd.DataFrame:
    """Parse a fredgraph CSV. The date column has been called DATE and
    observation_date over the years, so go by position, not name."""
    raw = pd.read_csv(io.StringIO(text), na_values=["."])
    raw.columns = ["date", "value"]
    raw["date"] = pd.to_datetime(raw["date"])
    return raw.dropna()


def get_fred_series(series_id: str) -> pd.DataFrame:
    r = http_get(FRED_CSV, params={"id": series_id})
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
