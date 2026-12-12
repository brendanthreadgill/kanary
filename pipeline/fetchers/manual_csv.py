"""Hand-entered data in data/manual/. Used where no API exists."""
import pandas as pd

from pipeline.core import MANUAL_DIR, AwaitingData, fetcher


@fetcher("manual_csv")
def fetch_manual_csv(params: dict, signal: dict) -> pd.DataFrame:
    """Read a CSV with a `date` column and a value column.

    With `entity_column`, rows are summed per date. With `require_entities`,
    only dates where every listed entity has a value are kept, so a quarter
    where you've entered three of four companies doesn't show a fake drop.
    """
    df = pd.read_csv(MANUAL_DIR / params["file"], parse_dates=["date"])
    col = params["value_column"]
    df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["date", col])

    ent = params.get("entity_column")
    if ent:
        required = params.get("require_entities")
        if required:
            df = df[df[ent].isin(required)]
            complete = df.groupby("date")[ent].nunique() == len(required)
            df = df[df["date"].isin(complete[complete].index)]
        df = df.groupby("date", as_index=False)[col].sum()

    if df.empty:
        raise AwaitingData(f"Add rows to data/manual/{params['file']}")
    return df.rename(columns={col: "value"})[["date", "value"]]
