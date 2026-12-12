"""US Treasury Daily Treasury Statement: withheld individual income and FICA
taxes, summed to calendar months. Amounts are in millions of dollars.

The statement was redesigned in February 2023, and withheld taxes moved:
- before: the Federal Tax Deposits table, "Withheld Income and Employment Taxes"
- after:  the Deposits and Withdrawals table, "Taxes - Withheld Individual/FICA"
This fetcher reads both and stitches them by date, preferring the newer table
on any day both report.
"""
import pandas as pd

from pipeline.core import fetcher, http_get, log

BASE = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/dts/"
NEW = {"endpoint": "deposits_withdrawals_operating_cash",
       "cat_field": "transaction_catg", "amt_field": "transaction_today_amt",
       "category": "Taxes - Withheld Individual/FICA"}
OLD = {"endpoint": "federal_tax_deposits",
       "cat_field": "tax_deposit_type", "amt_field": "tax_deposit_today_amt",
       "category": "Withheld Income and Employment Taxes"}


def _daily(src: dict, start: str) -> pd.Series:
    rows, page = [], 1
    while True:
        r = http_get(BASE + src["endpoint"], params={
            "fields": f"record_date,{src['cat_field']},{src['amt_field']}",
            "filter": f"record_date:gte:{start}",
            "page[size]": 10000,
            "page[number]": page,
        })
        payload = r.json()
        rows.extend(payload["data"])
        if page >= payload["meta"]["total-pages"]:
            break
        page += 1
    df = pd.DataFrame(rows)
    if df.empty:
        return pd.Series(dtype=float)
    df = df[df[src["cat_field"]] == src["category"]]
    df["date"] = pd.to_datetime(df["record_date"])
    df["amt"] = pd.to_numeric(df[src["amt_field"]], errors="coerce")
    return df.groupby("date")["amt"].sum()


@fetcher("treasury_withheld")
def fetch_treasury_withheld(params: dict, signal: dict) -> pd.DataFrame:
    start = params.get("start_date", "2013-01-01")
    new = _daily(NEW, start)
    try:
        old = _daily(OLD, start)
    except Exception as e:  # history is a bonus; recent data still scores
        log.warning("Older Treasury table unavailable (%s); using post-2023 data only", e)
        old = pd.Series(dtype=float)

    daily = pd.concat([old[~old.index.isin(new.index)], new]).sort_index()
    if daily.empty:
        raise RuntimeError("No withheld-tax rows found; a category name may have changed")

    monthly = daily.resample("MS").sum()
    last_day = daily.index.max()
    # Drop the current month unless the statement has reached its last few days.
    if (last_day + pd.offsets.MonthEnd(0) - last_day).days > 3:
        monthly = monthly[monthly.index < last_day.replace(day=1)]
    monthly = monthly[monthly > 0]   # months with no reporting at all
    return monthly.rename("value").rename_axis("date").reset_index()
