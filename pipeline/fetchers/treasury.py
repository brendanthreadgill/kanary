"""US Treasury Daily Treasury Statement: withheld individual income and FICA
taxes, summed to calendar months. Amounts are in millions of dollars."""
import pandas as pd

from pipeline.core import fetcher, http_get

DTS_URL = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/"
           "v1/accounting/dts/deposits_withdrawals_operating_cash")

# The category was renamed when the statement was redesigned in 2023; accept both.
CATEGORIES = ["Taxes - Withheld Individual/FICA",
              "Withheld Income and Employment Taxes"]


@fetcher("treasury_withheld")
def fetch_treasury_withheld(params: dict, signal: dict) -> pd.DataFrame:
    rows, page = [], 1
    while True:
        r = http_get(DTS_URL, params={
            "fields": "record_date,transaction_type,transaction_catg,transaction_today_amt",
            "filter": f"record_date:gte:{params.get('start_date', '2013-01-01')},"
                      "transaction_type:eq:Deposits",
            "page[size]": 10000,
            "page[number]": page,
        })
        payload = r.json()
        rows.extend(payload["data"])
        if page >= payload["meta"]["total-pages"]:
            break
        page += 1

    df = pd.DataFrame(rows)
    df = df[df["transaction_catg"].isin(CATEGORIES)]
    if df.empty:
        raise RuntimeError("No withheld-tax rows found; the category name may have changed")
    df["date"] = pd.to_datetime(df["record_date"])
    df["amt"] = pd.to_numeric(df["transaction_today_amt"], errors="coerce")

    monthly = df.set_index("date")["amt"].resample("MS").sum()
    last_day = df["date"].max()
    # Drop the current month unless the statement has reached its last few days.
    month_end = last_day + pd.offsets.MonthEnd(0)
    if (month_end - last_day).days > 3:
        monthly = monthly[monthly.index < last_day.replace(day=1)]
    return monthly.rename("value").reset_index()
