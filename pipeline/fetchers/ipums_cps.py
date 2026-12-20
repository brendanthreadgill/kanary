"""IPUMS CPS: how long unemployed people stay unemployed, by the occupation of
their last job.

How it works
- Requests only months it doesn't have yet (the first run backfills from
  `start_year`, which can take a while in the IPUMS queue).
- Stores a basket-agnostic cache, data/cache/cps_unemployed_by_occ.csv, with one
  row per month x occupation code. Any basket in config/occupations.yaml can
  be scored from it, so adding a second CPS signal needs no new download.
- Needs a free IPUMS API key in the IPUMS_API_KEY environment variable
  (a GitHub Actions secret when running there).
"""
import os
import re
from datetime import date
import tempfile
from pathlib import Path

import pandas as pd

from pipeline.core import CACHE_DIR, fetcher, load_occupations, log

CACHE_FILE = CACHE_DIR / "cps_unemployed_by_occ.csv"
VARIABLES = ["YEAR", "MONTH", "EMPSTAT", "OCC2010", "DURUNEMP", "WTFINL"]
UNEMPLOYED = [20, 21, 22]   # EMPSTAT: unemployed (experienced or new worker)
NO_OCCUPATION = {9920, 9999}
DURUNEMP_NIU = 999
CHUNK_MONTHS = 36           # months per extract request
BASIC_MONTHLY = re.compile(r"^cps(\d{4})_(\d{2})b$")


def load_cache() -> pd.DataFrame:
    if CACHE_FILE.exists():
        return pd.read_csv(CACHE_FILE, parse_dates=["date"])
    return pd.DataFrame(columns=["date", "occ2010", "n", "wsum", "wdur"])


def _aggregate(micro: pd.DataFrame) -> pd.DataFrame:
    m = micro[micro["EMPSTAT"].isin(UNEMPLOYED)
              & (micro["DURUNEMP"] < DURUNEMP_NIU)
              & ~micro["OCC2010"].isin(NO_OCCUPATION)].copy()
    m["date"] = pd.to_datetime(dict(year=m["YEAR"], month=m["MONTH"], day=1))
    m["wdur"] = m["WTFINL"] * m["DURUNEMP"]
    return (m.groupby(["date", "OCC2010"])
             .agg(n=("WTFINL", "size"), wsum=("WTFINL", "sum"), wdur=("wdur", "sum"))
             .reset_index().rename(columns={"OCC2010": "occ2010"}))


def _download(client, samples: list[str]) -> pd.DataFrame:
    from ipumspy import MicrodataExtract, readers

    def build(select: bool):
        ex = MicrodataExtract(collection="cps", samples=samples, variables=VARIABLES,
                              description="Kanary: unemployment duration")
        if select:
            ex.select_cases("EMPSTAT", UNEMPLOYED)
        return ex

    def submit(chosen, select=True):
        def go(ids):
            nonlocal samples
            samples = ids
            return client.submit_extract(build(select))
        return submit_dropping_unavailable(go, chosen)

    try:
        extract, samples = submit(samples)
    except Exception as e:  # case selection rejected: fall back to full sample
        log.warning("Case selection failed (%s); requesting full sample", e)
        extract, samples = submit(samples, select=False)
    if extract is None:
        return pd.DataFrame(columns=["date", "occ2010", "wsum", "wdur", "n"])

    log.info("IPUMS extract %s submitted for %d months; waiting...",
             extract.extract_id, len(samples))
    client.wait_for_extract(extract, timeout=3 * 3600)
    with tempfile.TemporaryDirectory() as tmp:
        client.download_extract(extract, download_dir=tmp)
        ddi_path = next(Path(tmp).glob("*.xml"))
        ddi = readers.read_ipums_ddi(ddi_path)
        data_path = Path(tmp) / ddi.file_description.filename
        micro = readers.read_microdata(ddi, data_path, subset=VARIABLES)
    return _aggregate(micro)


# Months the Census Bureau never fielded (Oct 2025: federal shutdown).
NEVER_FIELDED = {"cps2025_10b"}
SAMPLE_ID = re.compile(r"cps\d{4}_\d{2}b")


def candidate_samples(start_year: int, today: date | None = None) -> list[str]:
    """Every basic monthly CPS sample id from January of start_year through
    last month. IPUMS's sample list proved unreliable (it returned the same
    scattered few dozen months whatever page was asked for), so the ids are
    built from the calendar instead; months IPUMS hasn't released yet are
    dropped when an extract is submitted."""
    today = today or date.today()
    out, y, m = [], start_year, 1
    while (y, m) < (today.year, today.month):
        sid = f"cps{y}_{m:02d}b"
        if sid not in NEVER_FIELDED:
            out.append(sid)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def submit_dropping_unavailable(submit, samples: list[str]):
    """Call submit(samples). If IPUMS rejects ids it doesn't have, drop them
    and try again. Returns (result, samples actually used)."""
    samples = list(samples)
    for _ in range(12):
        try:
            return submit(samples), samples
        except Exception as e:
            named = set(SAMPLE_ID.findall(str(e))) & set(samples)
            if not named:
                # The error names no sample. If it's only the newest month
                # that's unreleased, dropping it fixes things; otherwise re-raise.
                newest = samples[-1]
                recent = (date.today() - date(int(newest[3:7]), int(newest[8:10]), 1)).days < 200
                if len(samples) > 1 and recent:
                    named = {newest}
                else:
                    raise
            log.info("IPUMS doesn't have %s yet; skipping", ", ".join(sorted(named)))
            samples = [s for s in samples if s not in named]
            if not samples:
                return None, []
    raise RuntimeError("IPUMS kept rejecting sample ids")


def update_cache(start_year: int) -> pd.DataFrame:
    cache = load_cache()
    key = os.environ.get("IPUMS_API_KEY")
    if not key:
        if len(cache):
            log.warning("IPUMS_API_KEY not set; scoring from cached CPS data only")
            return cache
        raise RuntimeError("IPUMS_API_KEY is not set (add it as a GitHub secret)")

    from ipumspy import IpumsApiClient
    client = IpumsApiClient(key)

    have = set(pd.to_datetime(cache["date"]).dt.strftime("%Y-%m")) if len(cache) else set()
    wanted = [sid for sid in candidate_samples(start_year)
              if f"{sid[3:7]}-{sid[8:10]}" not in have]
    log.info("CPS cache has %d months; requesting %d more", len(have), len(wanted))
    if not wanted:
        log.info("CPS cache is up to date")
        return cache

    for i in range(0, len(wanted), CHUNK_MONTHS):
        chunk = wanted[i:i + CHUNK_MONTHS]
        new = _download(client, chunk)
        cache = pd.concat([cache, new], ignore_index=True)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache.to_csv(CACHE_FILE, index=False, date_format="%Y-%m-%d")  # save as we go
    return cache


def basket_duration_ratio(cache: pd.DataFrame, codes: set[int], pool_months: int) -> pd.DataFrame:
    cache = cache.copy()
    cache["exposed"] = cache["occ2010"].astype(int).isin(codes)
    g = cache.groupby(["date", "exposed"])[["wsum", "wdur", "n"]].sum().unstack("exposed")
    g = g.sort_index().asfreq("MS")   # keep missing months (e.g. Oct 2025 shutdown) as gaps
    roll = g.rolling(pool_months, min_periods=max(1, pool_months - 1)).sum()
    exposed_mean = roll[("wdur", True)] / roll[("wsum", True)]
    other_mean = roll[("wdur", False)] / roll[("wsum", False)]
    out = (exposed_mean / other_mean).rename("value").dropna()
    log.info("CPS: latest pooled sample, exposed n=%s", int(roll[("n", True)].iloc[-1]))
    return out.reset_index()


@fetcher("cps_unemployment_duration")
def fetch_cps_duration(params: dict, signal: dict) -> pd.DataFrame:
    cache = update_cache(int(params.get("start_year", 2015)))
    basket = load_occupations()["cps_occ2010"][params["basket"]]
    codes = {int(c) for c in basket}

    counts = cache[cache["occ2010"].astype(int).isin(codes)].groupby("occ2010")["n"].sum()
    for c in codes - set(counts.index.astype(int)):
        log.warning("OCC2010 code %s has no responses: check the code", c)

    return basket_duration_ratio(cache, codes, int(params.get("pool_months", 3)))
