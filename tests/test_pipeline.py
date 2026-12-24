"""Offline tests: feed each parser a small sample in the real format, so a
broken parser is caught without hitting the network. Run: python -m pytest -q"""
import numpy as np
import pandas as pd
import pytest

from pipeline import fetchers  # noqa: F401
from pipeline.core import FETCHERS, load_config
from pipeline.fetchers import fred, ipums_cps, sec_edgar, treasury
from pipeline.scoring import score_signal, transform

SCORING = {"watch_at": 1.0, "alert_at": 2.0, "min_baseline_points": 8}


class FakeResp:
    def __init__(self, text=None, payload=None):
        self.text, self._payload = text, payload

    def json(self):
        return self._payload


def test_config_valid_and_every_fetcher_registered():
    cfg = load_config()
    assert len(cfg["signals"]) == 12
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


def test_drawdown_transform():
    df = pd.DataFrame({"date": pd.date_range("2020-01-01", periods=5, freq="MS"),
                       "value": [100, 120, 90, 120, 60]})
    out = transform(df, "drawdown_pct")["value"].round(6).tolist()
    assert out == [0, 0, -25, 0, -50]


def test_fred_spread_removes_seasonal_pattern(monkeypatch):
    dates = pd.date_range("2015-01-01", periods=48, freq="MS")
    young = [5 + (3 if d.month in (6, 7) else 0) for d in dates]   # graduation spike
    allw = [4] * 48
    csv = lambda vals: "date,v\n" + "\n".join(f"{d.date()},{v}" for d, v in zip(dates, vals))
    monkeypatch.setattr(fred, "http_get", lambda url, params, **k: FakeResp(
        csv(young) if params["id"] == "A" else csv(allw)))
    out = fred.fetch_fred_spread({"a": "A", "b": "B", "deseasonalize": True}, {})
    assert out["value"].round(6).nunique() == 1        # spike gone, flat gap remains


def test_sec_quarters_ttm_and_per_employee(monkeypatch, tmp_path):
    def entry(start, end, val, filed):
        return {"start": start, "end": end, "val": val, "filed": filed}
    usd = [
        entry("2024-09-01", "2024-11-30", 10, "2024-12-20"),
        entry("2024-12-01", "2025-02-28", 10, "2025-03-20"),
        entry("2025-03-01", "2025-05-31", 10, "2025-06-20"),
        entry("2024-09-01", "2025-08-31", 44, "2025-10-10"),   # FY only: Q4 = 44 - 30 = 14
        entry("2025-09-01", "2025-11-30", 12, "2025-12-20"),
        entry("2025-09-01", "2025-11-30", 11, "2026-12-20"),   # later restatement wins
    ]
    q = sec_edgar.quarterly_revenue({"units": {"USD": usd}})
    assert q.loc["2025-08-31"] == 14 and q.loc["2025-11-30"] == 11
    ttm = sec_edgar.trailing_twelve_months(q)
    assert list(ttm.values) == [44, 45]

    (tmp_path / "h.csv").write_text("date,headcount\n2025-08-31,2\n2025-11-30,3\n")
    monkeypatch.setattr(sec_edgar, "MANUAL_DIR", tmp_path)
    monkeypatch.setattr(sec_edgar, "_sec_get", lambda url: {"units": {"USD": usd}})
    out = sec_edgar.fetch_revenue_per_employee({"cik": 1, "headcount_file": "h.csv"}, {})
    assert out["value"].round(6).tolist() == [0.022, 0.015]   # $ thousands per person


def test_every_manual_csv_parses_cleanly():
    """Catches unquoted commas and other breakage in hand-entered files."""
    from pipeline.core import MANUAL_DIR
    for path in MANUAL_DIR.glob("*.csv"):
        df = pd.read_csv(path)
        assert "date" in df.columns, path.name
        pd.to_datetime(df["date"], format="%Y-%m-%d")      # raises if misaligned
        assert not isinstance(df.index, pd.MultiIndex) and df.index.dtype.kind == "i", path.name


def test_scrub_removes_emails():
    from pipeline.run import scrub
    assert "someone@example.com" not in scrub("user someone@example.com is not registered")


def test_weighted_mean_and_provisional_halving():
    from pipeline.scoring import effective_weight, weighted_mean
    assert weighted_mean([(2.0, 1.0), (0.0, 0.3), (None, 1.0)]) == round(2.0 / 1.3, 2)
    sig = {"weight": 0.6}
    assert effective_weight(sig, {"baseline": {"provisional": True}}, SCORING | {"provisional_weight_factor": 0.5}) == 0.3
    assert effective_weight(sig, {"baseline": {"provisional": False}}, SCORING) == 0.6


def test_chain_status_rules():
    from pipeline.scoring import chain_status
    rules = {"chain_watch_through": 3, "chain_alert_through": 5, "alert_if_stages_at_alert": 2}
    st = lambda *xs: [{"status": x} for x in xs]
    assert chain_status(st("watch", "watch", "alert", "watch", "calm"), rules) == \
        {"status": "watch", "lit_through": 4, "alerts": 1}
    assert chain_status(st("calm", "alert", "alert", "calm", "calm"), rules)["status"] == "alert"   # two alerts
    assert chain_status(st("watch", "no_data", "watch", "watch", "watch"), rules)["lit_through"] == 5  # gap skipped
    assert chain_status(st("watch", "watch", "calm", "alert", "watch"), rules) == \
        {"status": "calm", "lit_through": 2, "alerts": 1}
    assert chain_status(st("calm", "watch", "watch", "watch", "watch"), rules)["lit_through"] == 0


def test_cps_candidates_built_from_calendar():
    from datetime import date
    from pipeline.fetchers.ipums_cps import candidate_samples
    ids = candidate_samples(2025, today=date(2026, 1, 15))
    assert ids[0] == "cps2025_01b" and ids[-1] == "cps2025_12b"
    assert "cps2025_10b" not in ids          # shutdown month never fielded
    assert len(ids) == 11


def fake_ipums(available, calls=None):
    """Stands in for IPUMS: rejects a request, naming the ids it doesn't have."""
    def submit(ids):
        if calls is not None:
            calls.append(list(ids))
        bad = [i for i in ids if i not in available]
        if bad:
            raise RuntimeError("\n".join(f"Invalid sample name: {i}" for i in bad))
        return "ok"
    return submit


def test_cps_submit_retries_as_supplement_then_drops():
    from pipeline.fetchers.ipums_cps import submit_dropping_unavailable
    calls = []
    submit = fake_ipums({"cps2026_08s", "cps2026_09b"}, calls)
    result, used = submit_dropping_unavailable(
        submit, ["cps2026_08b", "cps2026_09b", "cps2026_10b"])
    assert result == "ok" and used == ["cps2026_08s", "cps2026_09b"]   # Oct isn't out at all
    assert len(calls) == 3


def test_cps_march_never_becomes_the_annual_survey():
    from pipeline.fetchers.ipums_cps import submit_dropping_unavailable
    calls = []
    submit = fake_ipums({"cps2026_03s", "cps2026_04s"}, calls)
    _, used = submit_dropping_unavailable(submit, ["cps2026_03b", "cps2026_04b"])
    assert used == ["cps2026_04s"]
    assert not any("cps2026_03s" in c for c in calls)


def test_cps_other_errors_are_not_mistaken_for_missing_months():
    from pipeline.fetchers.ipums_cps import submit_dropping_unavailable

    def submit(ids):
        raise RuntimeError("API key is invalid or expired")

    with pytest.raises(RuntimeError, match="invalid or expired"):
        submit_dropping_unavailable(submit, ["cps2026_10b", "cps2026_11b"])


def test_cps_coverage_warning():
    from datetime import date
    from pipeline.fetchers.ipums_cps import coverage_warning
    today = date(2026, 1, 15)
    months = [f"2025-{m:02d}-01" for m in range(1, 12) if m != 10]
    full = pd.DataFrame({"date": pd.to_datetime(months)})
    assert coverage_warning(full, 2025, today) is None    # only Dec, not out yet, is missing
    gappy = full[full["date"] != "2025-06-01"]
    assert coverage_warning(gappy, 2025, today) == "1 of 11 survey months are missing (2025-06)"


def test_cps_missing_key_shows_on_dashboard(monkeypatch, tmp_path):
    from pipeline import core, run
    monkeypatch.delenv("IPUMS_API_KEY", raising=False)
    monkeypatch.setattr(run, "STATUS_FILE", tmp_path / "status.json")
    monkeypatch.setattr(core, "SIGNAL_DIR", tmp_path)
    cfg = load_config()
    sid = "exposed_unemployment_duration"
    status = run.fetch_all(cfg, [sid])
    assert status[sid]["ok"] is True and "IPUMS_API_KEY is not set" in status[sid]["warning"]
    card = next(s for s in run.build_dashboard(cfg, status)["signals"] if s["id"] == sid)
    assert "IPUMS_API_KEY is not set" in card["fetch_warning"]


def test_chain_linked_yoy_ignores_missing_companies():
    import pandas as pd
    from pipeline.fetchers.manual_csv import chain_linked_yoy
    df = pd.DataFrame({
        "date": pd.to_datetime(["2016-03-31"] * 2 + ["2017-03-31"] * 3),
        "company": ["A", "B", "A", "B", "C"],
        "headcount": [100, 100, 110, 110, 999],   # C is new in 2017: must not count
    })
    out = chain_linked_yoy(df, "company", "headcount", 2)
    assert len(out) == 1 and abs(out["value"].iloc[0] - 10.0) < 1e-9


def test_sparse_signal_keeps_clean_baseline():
    import pandas as pd
    from pipeline.scoring import score_signal
    raw = pd.DataFrame({"date": pd.to_datetime([f"{y}-03-31" for y in range(2016, 2027)]),
                        "value": [10, 8, 2, 9, 7, 8, 20, -3, -2, 1, 0]})
    sig = {"direction": "lower_is_worse", "transform": "none", "frequency": "annual",
           "baseline": {"start": "2015-01-01", "end": "2019-12-31"},
           "min_baseline_points": 4}
    scoring = {"min_baseline_points": 8, "watch_at": 1, "alert_at": 2}
    out = score_signal(raw, sig, scoring, pd.Timestamp("2026-06-01"))
    assert out["baseline"]["end"] == "2019-03-31"       # window kept, not all history
    assert out["baseline"]["provisional"] is True       # still reduced weight
