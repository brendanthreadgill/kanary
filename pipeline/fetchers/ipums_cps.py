"""IPUMS CPS: how long unemployed people stay unemployed, by the occupation of
their last job.

How it works
- Requests only months it doesn't have yet (the first run backfills from
  `start_year`, which can take a while in the IPUMS queue).
- Stores a basket-agnostic cache, data/cache/cps_unemployed_by_occ.csv, with one
  row per month x occupation code. Any basket in config/occupations.yaml can
  be scored from it, so adding a second CPS signal needs no new download.
- IPUMS files each month under one of two ids: `cpsYYYY_MMb` (basic survey
  only) or `cpsYYYY_MMs` (basic survey plus that month's supplement). Both hold
  the monthly survey this signal uses. March is the exception: `03s` is the
  separate annual ASEC survey, so March is only ever requested as `03b`.
- Months it can't get are reported as a warning on the dashboard card.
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
EXTRACT_TIMEOUT = 3600      # seconds to wait for one extract. The full backfill is
                            # 3 extracts, and the whole job is cut off at 4 hours.
OVERDUE_AFTER_DAYS = 75     # a month missing longer than this isn't just unreleased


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
    client.wait_for_extract(extract, timeout=EXTRACT_TIMEOUT)
    with tempfile.TemporaryDirectory() as tmp:
        client.download_extract(extract, download_dir=tmp)
        ddi_path = next(Path(tmp).glob("*.xml"))
        ddi = readers.read_ipums_ddi(ddi_path)
        data_path = Path(tmp) / ddi.file_description.filename
        micro = readers.read_microdata(ddi, data_path, subset=VARIABLES)
    return _aggregate(micro)


# Months the Census Bureau never fielded (Oct 2025: federal shutdown).
NEVER_FIELDED = {"cps2025_10b"}
SAMPLE_ID = re.compile(r"cps\d{4}_\d{2}[bs]")


def candidate_samples(start_year: int, today: date | None = None) -> list[str]:
    """Every basic monthly CPS sample id from January of start_year through
    last month. IPUMS's sample list proved unreliable (it returned the same
    scattered few dozen months whatever page was asked for), so the ids are
    built from the calendar instead. All start as "b"; when an extract is
    submitted, ids IPUMS rejects are retried as "s", then dropped."""
    today = today or date.today()
    out, y, m = [], start_year, 1
    while (y, m) < (today.year, today.month):
        sid = f"cps{y}_{m:02d}b"
        if sid not in NEVER_FIELDED:
            out.append(sid)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def supplement_id(sid: str) -> str | None:
    """The "s" version of a "b" id, or None if there isn't a safe one.
    Never for March: 03s is the ASEC, a different survey."""
    if sid.endswith("b") and not sid.endswith("_03b"):
        return sid[:-1] + "s"
    return None


def submit_dropping_unavailable(submit, samples: list[str]):
    """Call submit(samples). If IPUMS rejects ids it doesn't have, swap each
    for its "s" version, or drop it if that was rejected too, and try again.
    Any other error is raised, so it shows up as a failed update.
    Returns (result, samples actually used)."""
    samples = list(samples)
    for _ in range(12):
        try:
            return submit(samples), samples
        except Exception as e:
            named = set(SAMPLE_ID.findall(str(e))) & set(samples)
            if not named:
                raise
            swaps = {sid: supplement_id(sid) for sid in named}
            gone = sorted(sid for sid, alt in swaps.items() if alt is None)
            if gone:
                log.info("IPUMS doesn't have %s; skipping", ", ".join(gone))
            if len(gone) < len(named):
                log.info("Retrying %d months under their supplement ids", len(named) - len(gone))
            samples = [swaps.get(sid, sid) for sid in samples]
            samples = [sid for sid in samples if sid]
            if not samples:
                return None, []
    raise RuntimeError("IPUMS kept rejecting sample ids")


def month_of(sid: str) -> str:
    return f"{sid[3:7]}-{sid[8:10]}"


def cached_months(cache: pd.DataFrame) -> set[str]:
    return set(pd.to_datetime(cache["date"]).dt.strftime("%Y-%m")) if len(cache) else set()


def coverage_warning(cache: pd.DataFrame, start_year: int, today: date | None = None) -> str | None:
    """Plain-language warning if months that should be out by now are missing.
    The newest month or two are normally just not released yet."""
    today = today or date.today()
    expected = [month_of(sid) for sid in candidate_samples(start_year, today)]
    have = cached_months(cache)
    missing = [m for m in expected if m not in have
               and (today - date(int(m[:4]), int(m[5:]), 1)).days > OVERDUE_AFTER_DAYS]
    if not missing:
        return None
    shown = ", ".join(missing[-3:])
    which = f"latest missing: {shown}" if len(missing) > 3 else shown
    return f"{len(missing)} of {len(expected)} survey months are missing ({which})"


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

    have = cached_months(cache)
    wanted = [sid for sid in candidate_samples(start_year)
              if month_of(sid) not in have]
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
    start_year = int(params.get("start_year", 2015))
    cache = update_cache(start_year)
    basket = load_occupations()["cps_occ2010"][params["basket"]]
    codes = {int(c) for c in basket}

    counts = cache[cache["occ2010"].astype(int).isin(codes)].groupby("occ2010")["n"].sum()
    for c in codes - set(counts.index.astype(int)):
        log.warning("OCC2010 code %s has no responses: check the code", c)

    out = basket_duration_ratio(cache, codes, int(params.get("pool_months", 3)))
    problems = [] if os.environ.get("IPUMS_API_KEY") else \
        ["IPUMS_API_KEY is not set, so no new months were requested"]
    gaps = coverage_warning(cache, start_year)
    if gaps:
        problems.append(gaps)
    if problems:
        out.attrs["warning"] = ". ".join(problems)   # run.py passes this to the dashboard
        log.warning("CPS: %s", out.attrs["warning"])
    return out
