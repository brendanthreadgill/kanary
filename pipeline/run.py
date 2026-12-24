"""Entry point.

    python -m pipeline.run                 fetch every signal, then build the dashboard
    python -m pipeline.run --only temp_help_employment pbs_hires_rate
    python -m pipeline.run --skip-fetch    rebuild the dashboard from stored data

A failing source never breaks the run: its previous data is kept, the error is
recorded, and the dashboard shows it.
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import traceback
from datetime import datetime, timezone

import pandas as pd

from pipeline import fetchers  # noqa: F401  (imports register every fetcher)
from pipeline.core import (DATA_DIR, DOCS_DATA, FETCHERS, AwaitingData, clean_series,
                           load_config, load_series, log, save_series)
from pipeline.scoring import (chain_status, effective_weight, mean_or_none, score_signal,
                              status_for, weighted_mean)

STATUS_FILE = DATA_DIR / "fetch_status.json"


EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def scrub(text: str) -> str:
    """Remove email addresses: error text is committed to a public repo."""
    return EMAIL.sub("[email removed]", text)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_all(cfg: dict, only: list[str] | None) -> dict:
    status = json.loads(STATUS_FILE.read_text()) if STATUS_FILE.exists() else {}
    for sig in cfg["signals"]:
        sid = sig["id"]
        if only and sid not in only:
            continue
        fn = FETCHERS.get(sig["fetcher"])
        entry = status.setdefault(sid, {})
        entry["last_attempt"] = now_iso()
        try:
            if fn is None:
                raise KeyError(f"No fetcher registered as '{sig['fetcher']}'")
            raw = fn(sig.get("params", {}), sig)
            warning = raw.attrs.get("warning")   # worked, but with a problem worth showing
            df = clean_series(raw)
            if df.empty:
                raise ValueError("Fetcher returned no rows")
            save_series(sid, df)
            entry.update(ok=True, error=None, awaiting=None,
                         warning=scrub(warning)[:300] if warning else None,
                         last_success=now_iso(), rows=len(df))
            log.info("%s %-32s %5d rows, latest %s", "WARN" if warning else "OK  ", sid, len(df),
                     df["date"].max().date())
        except AwaitingData as e:
            entry.update(ok=True, error=None, awaiting=str(e))
            log.info("WAIT %-32s %s", sid, e)
        except Exception as e:  # keep old data, record the problem
            entry.update(ok=False, error=scrub(f"{type(e).__name__}: {e}")[:300])
            log.error("FAIL %-32s %s", sid, scrub(str(e)))
            log.debug(traceback.format_exc())
    STATUS_FILE.write_text(json.dumps(status, indent=2))
    return status


def build_dashboard(cfg: dict, status: dict) -> dict:
    scoring = cfg["scoring"]
    today = pd.Timestamp.now().normalize()
    signals_out = []
    for sig in cfg["signals"]:
        scored = score_signal(load_series(sig["id"]), sig, scoring, today)
        st = status.get(sig["id"], {})
        signals_out.append({
            "id": sig["id"], "name": sig["name"], "stage": sig["stage"],
            "why": " ".join(sig.get("why", "").split()),
            "units": sig.get("units", ""), "direction": sig["direction"],
            "frequency": sig.get("frequency"), "transform": sig.get("transform", "none"),
            "source_name": sig.get("source_name"), "source_url": sig.get("source_url"),
            "manual": sig["fetcher"] == "manual_csv",
            "fetch_error": None if st.get("ok", True) else st.get("error"),
            "awaiting": st.get("awaiting"),
            "fetch_warning": st.get("warning"),
            "last_success": st.get("last_success"),
            "weight": float(sig.get("weight", 1.0)),
            "effective_weight": effective_weight(sig, scored, scoring),
            "weight_reason": sig.get("weight_reason", ""),
            **scored,
        })

    stages_out = []
    for stage in cfg["stages"]:
        members = [s for s in signals_out if s["stage"] == stage["id"]]
        stress = weighted_mean([(s["latest"]["stress"], s["effective_weight"])
                                for s in members if s["latest"]])
        stages_out.append({
            **stage, "signals": [s["id"] for s in members], "stress": stress,
            "status": status_for(stress, scoring["watch_at"], scoring["alert_at"]),
            "scored": sum(1 for s in members if s["latest"] and s["latest"]["stress"] is not None),
        })

    scored_sigs = [s for s in signals_out if s["latest"] and s["latest"]["stress"] is not None]
    chain = chain_status(stages_out, scoring)
    return {
        "generated_at": now_iso(),
        "thresholds": {"watch_at": scoring["watch_at"], "alert_at": scoring["alert_at"],
                       "chain_watch_through": scoring.get("chain_watch_through", 3),
                       "chain_alert_through": scoring.get("chain_alert_through", 5),
                       "alert_if_stages_at_alert": scoring.get("alert_if_stages_at_alert", 2)},
        "overall": {
            "stress": weighted_mean([(s["latest"]["stress"], s["effective_weight"]) for s in scored_sigs]),
            "stress_unweighted": mean_or_none([s["latest"]["stress"] for s in scored_sigs]),
            "status": chain["status"],
            "lit_through": chain["lit_through"],
            "alerts": chain["alerts"],
            "stages_flashing": sum(1 for s in stages_out if s["status"] in ("watch", "alert")),
            "stages_total": len(stages_out),
        },
        "stages": stages_out,
        "signals": signals_out,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", help="signal ids to fetch")
    ap.add_argument("--skip-fetch", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)-7s %(message)s")

    cfg = load_config()
    if args.skip_fetch:
        status = json.loads(STATUS_FILE.read_text()) if STATUS_FILE.exists() else {}
    else:
        status = fetch_all(cfg, args.only)

    dash = build_dashboard(cfg, status)
    DOCS_DATA.mkdir(parents=True, exist_ok=True)
    (DOCS_DATA / "dashboard.json").write_text(json.dumps(dash, separators=(",", ":")))
    o = dash["overall"]
    log.info("Dashboard written. %s: lit through stage %d of %d, weighted stress %s "
             "(unweighted %s)", o["status"], o["lit_through"], o["stages_total"],
             o["stress"], o["stress_unweighted"])


if __name__ == "__main__":
    main()
