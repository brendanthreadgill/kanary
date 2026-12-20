"""Hand-entered data in data/manual/. Used where no API exists."""
import pandas as pd

from pipeline.core import MANUAL_DIR, AwaitingData, fetcher


@fetcher("manual_csv")
def fetch_manual_csv(params: dict, signal: dict) -> pd.DataFrame:
    """Read a CSV with a `date` column and a value column.

    With `entity_column`, rows are summed per date. With `require_entities`,
    only dates where every listed entity has a value are kept, so a quarter
    where you've entered three of four companies doesn't show a fake drop.
    With `chain_link: true`, the output is already a year-over-year % change
    built from matched entities (see chain_linked_yoy); set transform: none.
    """
    df = pd.read_csv(MANUAL_DIR / params["file"], parse_dates=["date"])
    col = params["value_column"]
    df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["date", col])

    ent = params.get("entity_column")
    if ent and params.get("chain_link"):
        df = chain_linked_yoy(df, ent, col, int(params.get("min_entities", 2)))
        col = "value"
    elif ent:
        required = params.get("require_entities")
        if required:
            df = df[df[ent].isin(required)]
            complete = df.groupby("date")[ent].nunique() == len(required)
            df = df[df["date"].isin(complete[complete].index)]
        df = df.groupby("date", as_index=False)[col].sum()

    if df.empty:
        raise AwaitingData(f"Add rows to data/manual/{params['file']}")
    return df.rename(columns={col: "value"})[["date", "value"]]


def chain_linked_yoy(df: pd.DataFrame, ent: str, col: str, min_entities: int) -> pd.DataFrame:
    """Year-over-year % change in the combined total, using only the entities
    that have a value at both ends of each comparison.

    Hand-entered history is patchy (one company's 2017 figure may be missing),
    and summing whatever is present would show fake jumps. Comparing like with
    like at each date avoids that. The year-ago date may be up to 40 days off.
    """
    wide = df.pivot_table(index="date", columns=ent, values=col, aggfunc="last").sort_index()
    rows = []
    for t in wide.index:
        gap = (wide.index - (t - pd.DateOffset(years=1))).days
        near = [d for d, g in zip(wide.index, gap) if abs(g) <= 40]
        if not near:
            continue
        t0 = min(near, key=lambda d: abs((d - (t - pd.DateOffset(years=1))).days))
        both = wide.loc[t].notna() & wide.loc[t0].notna()
        if both.sum() < min_entities:
            continue
        now, then = wide.loc[t, both].sum(), wide.loc[t0, both].sum()
        rows.append({"date": t, "value": (now / then - 1) * 100})
    return pd.DataFrame(rows, columns=["date", "value"])
