"""Turn each signal's raw series into a comparable "stress" score.

stress = how many standard deviations today's value is from its baseline
("normal") period, signed so that positive always means "moving the way the
thesis predicts". That puts temp jobs, tax receipts and delinquency rates on
one scale, so they can be averaged into stage scores.
"""
from __future__ import annotations

import math

import pandas as pd

STALE_AFTER_DAYS = {"daily": 14, "weekly": 21, "monthly": 75, "quarterly": 200, "annual": 560}


# ---------------------------------------------------------------------------
# Transforms
# ---------------------------------------------------------------------------
def _yoy_pct(s: pd.DataFrame) -> pd.DataFrame:
    """% change vs. the value about one year earlier (works for any frequency)."""
    s = s.sort_values("date")
    prior = s.rename(columns={"value": "prior"}).copy()
    prior["date"] = prior["date"] + pd.DateOffset(years=1)
    m = pd.merge_asof(s, prior, on="date", direction="nearest",
                      tolerance=pd.Timedelta(days=40))
    m["value"] = (m["value"] / m["prior"] - 1) * 100
    return m[["date", "value"]].dropna()


def transform(df: pd.DataFrame, kind: str) -> pd.DataFrame:
    df = df.sort_values("date").reset_index(drop=True)
    if kind in (None, "none"):
        return df
    if kind == "yoy_pct":
        return _yoy_pct(df)
    if kind == "drawdown_pct":
        # % below the highest value seen so far (0 at a new high). Keeps a
        # long slide visible after year-over-year change has flattened out.
        return df.assign(value=(df["value"] / df["value"].cummax() - 1) * 100)
    if kind == "yoy_pct_3m":
        rolled = df.assign(value=df["value"].rolling(3).sum()).dropna()
        return _yoy_pct(rolled)
    raise ValueError(f"Unknown transform: {kind}")


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------
def status_for(stress: float | None, watch_at: float, alert_at: float) -> str:
    if stress is None or (isinstance(stress, float) and math.isnan(stress)):
        return "no_data"
    if stress >= alert_at:
        return "alert"
    if stress >= watch_at:
        return "watch"
    return "calm"


def score_signal(raw: pd.DataFrame | None, sig: dict, scoring: dict,
                 today: pd.Timestamp) -> dict:
    out = {"latest": None, "baseline": None, "history": [], "stale": False,
           "note": None}
    if raw is None or raw.empty:
        out["note"] = "No data yet"
        return out

    s = transform(raw, sig.get("transform", "none"))
    if s.empty:
        out["note"] = "Needs a year of data before it can be scored"
        return out

    b = sig.get("baseline", {})
    window = s[(s["date"] >= pd.Timestamp(b.get("start", "1900-01-01")))
               & (s["date"] <= pd.Timestamp(b.get("end", "2100-01-01")))]
    # Fewer points than the global minimum makes the baseline provisional
    # (half weight). Only fall back to all history if there are fewer than the
    # signal's own minimum, so sparse annual signals keep their clean window.
    provisional = len(window) < scoring["min_baseline_points"]
    keep_window = len(window) >= sig.get("min_baseline_points", scoring["min_baseline_points"])
    thin_window = provisional and keep_window
    if provisional and not keep_window:
        window = s                       # fall back to all history, and say so

    mu, sd = window["value"].mean(), window["value"].std()
    sign = 1 if sig["direction"] == "higher_is_worse" else -1
    if len(window) < 3 or not sd or math.isnan(sd):
        s = s.assign(stress=float("nan"))
        out["note"] = "Needs a few more readings before it can be scored"
    else:
        s = s.assign(stress=sign * (s["value"] - mu) / sd)

    last = s.iloc[-1]
    stress = None if math.isnan(last["stress"]) else round(float(last["stress"]), 2)
    out["latest"] = {
        "date": last["date"].strftime("%Y-%m-%d"),
        "value": round(float(last["value"]), 3),
        "stress": stress,
        "status": status_for(stress, scoring["watch_at"], scoring["alert_at"]),
    }
    out["baseline"] = {
        "start": window["date"].min().strftime("%Y-%m-%d"),
        "end": window["date"].max().strftime("%Y-%m-%d"),
        "mean": round(float(mu), 3),
        "sd": None if not sd or math.isnan(sd) else round(float(sd), 3),
        "provisional": provisional,
    }
    if thin_window and not out["note"]:
        out["note"] = (f"Normal period has only {len(window)} readings, so this "
                       "counts at reduced weight")
    elif provisional and not out["note"]:
        out["note"] = "Scored against all history so far, because the normal period has too little data"

    age = (today - last["date"]).days
    out["stale"] = age > STALE_AFTER_DAYS.get(sig.get("frequency"), 120)

    hist = s[s["date"] >= pd.Timestamp("2010-01-01")]
    out["history"] = [
        [d.strftime("%Y-%m-%d"), round(float(v), 3),
         None if math.isnan(z) else round(float(z), 2)]
        for d, v, z in zip(hist["date"], hist["value"], hist["stress"])
    ]
    return out


def mean_or_none(values):
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def weighted_mean(pairs):
    """Mean of (value, weight) pairs, ignoring missing values."""
    pairs = [(v, w) for v, w in pairs if v is not None and w]
    total = sum(w for _, w in pairs)
    return round(sum(v * w for v, w in pairs) / total, 2) if total else None


def effective_weight(sig: dict, scored: dict, scoring: dict) -> float:
    """The signal's configured weight, reduced while its baseline is provisional."""
    w = float(sig.get("weight", 1.0))
    if scored.get("baseline") and scored["baseline"].get("provisional"):
        w *= scoring.get("provisional_weight_factor", 0.5)
    return round(w, 3)


def chain_status(stages: list[dict], scoring: dict) -> dict:
    """How far the chain has lit up. Walk the stages in order, skipping ones
    with no data; count stages at Watch or above until the first calm one."""
    lit_through = 0
    for i, st in enumerate(stages, start=1):
        if st["status"] == "no_data":
            continue
        if st["status"] in ("watch", "alert"):
            lit_through = i
        else:
            break
    alerts = sum(1 for st in stages if st["status"] == "alert")
    if lit_through >= scoring.get("chain_alert_through", len(stages)) \
            or alerts >= scoring.get("alert_if_stages_at_alert", 2):
        status = "alert"
    elif lit_through >= scoring.get("chain_watch_through", 3):
        status = "watch"
    else:
        status = "calm"
    return {"status": status, "lit_through": lit_through, "alerts": alerts}
