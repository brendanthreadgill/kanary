"""Shared plumbing: paths, config loading, the fetcher registry, HTTP, storage.

Every fetcher is a function that takes (params, signal) and returns a pandas
DataFrame with exactly two columns: `date` (datetime) and `value` (float).
Everything downstream (storage, scoring, the dashboard) relies only on that
contract, which is what makes signals plug-in.
"""
from __future__ import annotations

import logging
import os
import pathlib
import time
from typing import Callable

import pandas as pd
import requests
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
SIGNAL_DIR = DATA_DIR / "signals"
MANUAL_DIR = DATA_DIR / "manual"
CACHE_DIR = DATA_DIR / "cache"
DOCS_DATA = ROOT / "docs" / "data"

USER_AGENT = os.environ.get(
    "SIGNALS_USER_AGENT", "Kanary/1.0 (personal research dashboard)"
)

log = logging.getLogger("signals")

# ---------------------------------------------------------------------------
# Fetcher registry
# ---------------------------------------------------------------------------
FETCHERS: dict[str, Callable[[dict, dict], pd.DataFrame]] = {}


class AwaitingData(Exception):
    """Raised when a source is fine but has nothing in it yet (e.g. an empty
    hand-entry CSV). Shown on the dashboard as 'awaiting data', not an error."""


def fetcher(name: str):
    """Decorator: register a function as the fetcher called `name`."""

    def deco(fn):
        if name in FETCHERS:
            raise ValueError(f"Fetcher '{name}' registered twice")
        FETCHERS[name] = fn
        return fn

    return deco


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
def load_yaml(name: str) -> dict:
    with open(CONFIG_DIR / name, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_config() -> dict:
    cfg = load_yaml("signals.yaml")
    stage_ids = {s["id"] for s in cfg["stages"]}
    seen = set()
    for sig in cfg["signals"]:
        if sig["id"] in seen:
            raise ValueError(f"Duplicate signal id: {sig['id']}")
        seen.add(sig["id"])
        if sig["stage"] not in stage_ids:
            raise ValueError(f"{sig['id']}: unknown stage '{sig['stage']}'")
    return cfg


def load_occupations() -> dict:
    return load_yaml("occupations.yaml")


# ---------------------------------------------------------------------------
# HTTP with retries
# ---------------------------------------------------------------------------
def http_get(url: str, params: dict | None = None, retries: int = 3,
             timeout: int = 45, headers: dict | None = None) -> requests.Response:
    hdrs = {"User-Agent": USER_AGENT}
    hdrs.update(headers or {})
    last_err = None
    for attempt in range(retries):
        try:
            r = requests.get(url, params=params, headers=hdrs, timeout=timeout)
            if r.status_code == 200:
                return r
            last_err = RuntimeError(f"HTTP {r.status_code} from {url}")
            if r.status_code in (400, 401, 403, 404):
                break  # retrying won't help
        except requests.RequestException as e:
            # Don't keep the raw exception: its text can include the full URL,
            # API keys and all, and the status file is committed publicly.
            host = requests.utils.urlparse(url).netloc
            last_err = RuntimeError(f"{type(e).__name__} contacting {host}")
        if attempt < retries - 1:
            time.sleep(2 ** attempt * 3)
    raise last_err


# ---------------------------------------------------------------------------
# Storage: one tidy CSV per signal
# ---------------------------------------------------------------------------
def clean_series(df: pd.DataFrame) -> pd.DataFrame:
    """Enforce the fetcher contract: date + value, sorted, no gaps or dupes."""
    missing = {"date", "value"} - set(df.columns)
    if missing:
        raise ValueError(f"Fetcher output missing columns: {missing}")
    out = df[["date", "value"]].copy()
    out["date"] = pd.to_datetime(out["date"])
    out["value"] = pd.to_numeric(out["value"], errors="coerce")
    out = out.dropna().drop_duplicates("date", keep="last").sort_values("date")
    return out.reset_index(drop=True)


def save_series(signal_id: str, df: pd.DataFrame) -> pathlib.Path:
    SIGNAL_DIR.mkdir(parents=True, exist_ok=True)
    path = SIGNAL_DIR / f"{signal_id}.csv"
    clean_series(df).to_csv(path, index=False, date_format="%Y-%m-%d")
    return path


def load_series(signal_id: str) -> pd.DataFrame | None:
    path = SIGNAL_DIR / f"{signal_id}.csv"
    if not path.exists():
        return None
    df = pd.read_csv(path, parse_dates=["date"])
    return df if len(df) else None
