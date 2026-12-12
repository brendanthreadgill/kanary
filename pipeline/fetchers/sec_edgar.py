"""SEC EDGAR XBRL data: company revenue from 10-Q and 10-K filings.

The SEC asks every automated client to identify itself with a contact
address. Set SEC_USER_AGENT (a GitHub secret) to something like
"Kanary your-name@example.com"; without it the SEC may refuse requests.
"""
import os

import pandas as pd

from pipeline.core import MANUAL_DIR, AwaitingData, fetcher, http_get

CONCEPT_URL = "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/us-gaap/{concept}.json"


def _sec_get(url: str):
    ua = os.environ.get("SEC_USER_AGENT") or "Kanary personal research dashboard"
    return http_get(url, headers={"User-Agent": ua}).json()


def quarterly_revenue(payload: dict) -> pd.Series:
    """3-month revenue by quarter end. Where a filing only gives the fiscal
    year, the missing quarter is derived as the year minus its other three."""
    rows = pd.DataFrame(payload["units"]["USD"])
    rows["start"] = pd.to_datetime(rows["start"])
    rows["end"] = pd.to_datetime(rows["end"])
    rows["days"] = (rows["end"] - rows["start"]).dt.days
    rows = rows.sort_values("filed")              # later filings (restatements) win

    q = rows[rows["days"].between(80, 100)].drop_duplicates("end", keep="last")
    quarters = q.set_index("end")["val"].astype(float)

    years = rows[rows["days"].between(350, 380)].drop_duplicates("end", keep="last")
    for _, fy in years.iterrows():
        inside = quarters[(quarters.index > fy["start"]) & (quarters.index <= fy["end"])]
        if len(inside) == 3 and fy["end"] not in quarters.index:
            quarters.loc[fy["end"]] = float(fy["val"]) - inside.sum()
    return quarters.sort_index()


def trailing_twelve_months(quarters: pd.Series) -> pd.Series:
    """Sum of each quarter and the three before it, only where all four are
    consecutive (no gaps)."""
    out = {}
    idx = list(quarters.index)
    for i in range(3, len(idx)):
        window = idx[i - 3:i + 1]
        gaps = [(b - a).days for a, b in zip(window, window[1:])]
        if all(80 <= g <= 100 for g in gaps):
            out[idx[i]] = quarters.loc[window].sum()
    return pd.Series(out, dtype=float).sort_index()


@fetcher("sec_revenue_per_employee")
def fetch_revenue_per_employee(params: dict, signal: dict) -> pd.DataFrame:
    """Trailing-12-month revenue divided by headcount, in thousands of dollars
    per person, on each date that has a hand-entered headcount."""
    payload = _sec_get(CONCEPT_URL.format(cik=int(params["cik"]),
                                          concept=params.get("concept", "Revenues")))
    ttm = trailing_twelve_months(quarterly_revenue(payload))

    heads = pd.read_csv(MANUAL_DIR / params["headcount_file"], parse_dates=["date"])
    heads = heads.dropna(subset=["headcount"]).sort_values("date")
    if heads.empty:
        raise AwaitingData(f"Add rows to data/manual/{params['headcount_file']}")

    merged = pd.merge_asof(heads, ttm.rename("ttm").rename_axis("date").reset_index(),
                           on="date", direction="nearest", tolerance=pd.Timedelta(days=10))
    merged["value"] = merged["ttm"] / merged["headcount"] / 1000
    return merged[["date", "value"]].dropna()
