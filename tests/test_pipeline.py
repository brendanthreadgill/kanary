"""Offline tests: feed each parser a small sample in the real format, so a
broken parser is caught without hitting the network. Run: python -m pytest -q"""
import numpy as np
import pandas as pd
import pytest

from pipeline import fetchers  # noqa: F401
from pipeline.core import FETCHERS, load_config
from pipeline.fetchers import fred, ipums_cps, treasury
from pipeline.scoring import score_signal, transform

SCORING = {"watch_at": 1.0, "alert_at": 2.0, "min_baseline_points": 8}


class FakeResp:
    def __init__(self, text=None, payload=None):
        self.text, self._payload = text, payload

    def json(self):
        return self._payload


def test_config_valid_and_every_fetcher_registered():
    cfg = load_config()
    assert len(cfg["signals"]) == 9
    for sig in cfg["signals"]:
        assert sig["fetcher"] in FETCHERS, sig["id"]


def test_fred_csv_both_header_styles():
    for header in ("DATE", "observation_date"):
        df = fred.read_fred_csv(f"{header},X\n2024-01-01,1.5\n2024-02-01,.\n2024-03-01,2\n")
        assert list(df["value"]) == [1.5, 2.0]


def test_fred_divergence(monkeypatch):
    q = pd.date_range("2018-01-01", periods=12, freq="QS")
    m = pd.date_range("2018-01-01", periods=36, freq="MS")
    profits = "date,v\n" + "\n".join(f"{d.date()},{100 * 1.1 ** i}" for i, d in enumerate(q))
    jobs = "date,v\n" + "\n".join(f"{d.date()},1000" for d in m)
    monkeypatch.setattr(fred, "http_get",
                        lambda url, params, **k: FakeResp(profits if params["id"] == "CP" else jobs))
    out = fred.fetch_fred_divergence({"numerator": ["CP"], "denominator": ["A", "B"]}, {})
    # profits +10%/qtr => ~46.4% YoY; flat jobs => 0% => gap ~46.4
    assert out["value"].round(1).eq(46.4).all()


def test_treasury_stitches_old_and_new_tables(monkeypatch):
    old_days = pd.bdate_range("2023-01-02", "2023-02-28")
    new_days = pd.bdate_range("2023-02-15", "2023-03-15")
    old = [{"record_date": str(d.date()), "tax_deposit_type": "Withheld Income and Employment Taxes",
            "tax_deposit_today_amt": "5"} for d in old_days]
    old.append({"record_date": "2023-01-03", "tax_deposit_type": "Excise Taxes",
                "tax_deposit_today_amt": "999"})
    new = [{"record_date": str(d.date()), "transaction_catg": "Taxes - Withheld Individual/FICA",
            "transaction_today_amt": "10"} for d in new_days]

    def fake_get(url, params, **k):
        data = old if url.endswith("federal_tax_deposits") else new
        return FakeResp(payload={"data": data, "meta": {"total-pages": 1}})

    monkeypatch.setattr(treasury, "http_get", fake_get)
    out = treasury.fetch_treasury_withheld({}, {}).set_index("date")["value"]
    jan = 5 * sum(d.month == 1 for d in old_days)
    feb = (5 * sum(d.month == 2 and d.day < 15 for d in old_days)
           + 10 * sum(d.month == 2 for d in new_days))   # new table wins on overlap days
    assert list(out.index.month) == [1, 2]                # partial March dropped
    assert out.iloc[0] == jan and out.iloc[1] == feb


def test_fred_api_json():
    payload = {"observations": [{"date": "2024-01-01", "value": "1.5"},
                                {"date": "2024-02-01", "value": "."}]}
    df = fred.read_fred_json(payload)
    assert list(df["value"]) == [1.5]


def test_errors_never_include_api_keys(monkeypatch):
    import requests
    from pipeline import core

    def boom(*a, **k):
        raise requests.ConnectionError("Max retries exceeded with url: /x?api_key=SECRET123")

    monkeypatch.setattr(core.requests, "get", boom)
    monkeypatch.setattr(core.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError) as e:
        core.http_get("https://api.stlouisfed.org/fred/series/observations",
                      params={"api_key": "SECRET123"})
    assert "SECRET123" not in str(e.value)


def test_cps_aggregate_and_ratio():
    rows = []
    for month in (1, 2, 3):
        rows += [dict(YEAR=2024, MONTH=month, EMPSTAT=21, OCC2010=800, DURUNEMP=20, WTFINL=1.0),
                 dict(YEAR=2024, MONTH=month, EMPSTAT=21, OCC2010=4720, DURUNEMP=10, WTFINL=1.0),
                 dict(YEAR=2024, MONTH=month, EMPSTAT=10, OCC2010=800, DURUNEMP=999, WTFINL=1.0),
                 dict(YEAR=2024, MONTH=month, EMPSTAT=22, OCC2010=9920, DURUNEMP=5, WTFINL=1.0)]
    agg = ipums_cps._aggregate(pd.DataFrame(rows))
    assert set(agg["occ2010"]) == {800, 4720}     # employed and no-occupation rows dropped
    ratio = ipums_cps.basket_duration_ratio(agg, {800}, pool_months=3)
    assert ratio["value"].round(6).eq(2.0).all()


def test_scoring_direction_and_status():
    dates = pd.date_range("2014-01-01", periods=80, freq="MS")
    vals = np.r_[np.random.default_rng(0).normal(0, 1, 79), 5.0]
    raw = pd.DataFrame({"date": dates, "value": vals})
    sig = {"direction": "lower_is_worse", "transform": "none", "frequency": "monthly",
           "baseline": {"start": "2014-01-01", "end": "2019-12-31"}}
    out = score_signal(raw, sig, SCORING, dates[-1])
    assert out["latest"]["stress"] < 0 and out["latest"]["status"] == "calm"
    sig["direction"] = "higher_is_worse"
    assert score_signal(raw, sig, SCORING, dates[-1])["latest"]["status"] == "alert"


def test_yoy_transform_quarterly():
    df = pd.DataFrame({"date": pd.date_range("2020-01-01", periods=8, freq="QS"),
                       "value": [100, 100, 100, 100, 110, 110, 110, 110]})
    out = transform(df, "yoy_pct")
    assert len(out) == 4 and out["value"].round(6).eq(10).all()


def test_provisional_baseline_flag():
    raw = pd.DataFrame({"date": pd.date_range("2024-01-01", periods=10, freq="MS"),
                        "value": range(10)})
    sig = {"direction": "higher_is_worse", "transform": "none", "frequency": "monthly",
           "baseline": {"start": "2015-01-01", "end": "2019-12-31"}}
    out = score_signal(raw, sig, SCORING, pd.Timestamp("2024-11-01"))
    assert out["baseline"]["provisional"] is True
