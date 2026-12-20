# Kanary

A personal early-warning dashboard for one thesis: **AI automation will hit
mid-level white-collar jobs faster than expected, and because those jobs
disappear across every industry at once, the people who lose them won't find
equivalent work. Their spending props up the US consumer economy, so the
damage eventually reaches consumer spending and consumer credit.**

The signals are ordered along the chain the thesis predicts, so the early
stages can warn before the headlines do:

| Stage | Signal | Source | Updates |
|---|---|---|---|
| 1 Adoption | Profit growth minus white-collar job growth | FRED | Quarterly |
| 1 Adoption | Accenture revenue per employee | SEC EDGAR + hand-entered headcount | Quarterly |
| 2 First dominoes | Indian IT headcount (TCS, Infosys, Wipro, HCLTech) | Hand-entered | Quarterly |
| 2 First dominoes | Philippine outsourcing-heavy services exports | Hand-entered | Annual |
| 2 First dominoes | US temporary help employment | FRED | Monthly |
| 2 First dominoes | Temp help employment, distance below peak | FRED | Monthly |
| 3 Hiring freeze | Postings: AI-exposed ÷ in-person occupations | Indeed Hiring Lab | Weekly |
| 3 Hiring freeze | Hires rate, professional & business services | FRED (JOLTS) | Monthly |
| 3 Hiring freeze | Young college graduates' unemployment minus everyone's | FRED (BLS) | Monthly |
| 4 Non-recovery | Unemployment duration, exposed ÷ everyone else | IPUMS CPS | Monthly |
| 5 Household strain | Federal income tax withheld (wage proxy) | US Treasury | Monthly |
| 5 Household strain | Bank mortgage delinquency rate (prime-heavy) | FRED | Quarterly |

---

## One-time setup

### 1. Put the code on GitHub
1. On github.com, click **New repository**. Name it `kanary`.
   Choose **Public** (GitHub Pages is free for public repos; private repos
   need a paid plan for Pages. Everything here is public data anyway.)
   Don't add a README, .gitignore, or license: the repo should start empty.
2. In a terminal, from this folder:
   ```bash
   git init
   git add .
   git commit -m "Initial commit"
   git branch -M main
   git remote add origin https://github.com/YOUR-USERNAME/kanary.git
   git push -u origin main
   ```
   If `git push` asks for a password, the easiest fix is installing the
   GitHub CLI and running `gh auth login` once.

### 2. Turn on the website
Repo **Settings → Pages**. Under "Build and deployment", choose
**Deploy from a branch**, branch `main`, folder `/docs`. Save. A minute later
the site is at `https://YOUR-USERNAME.github.io/kanary/`.

On your iPhone, open that address in Safari, tap **Share → Add to Home Screen**.
Kanary then opens full screen with its own icon, like an app.

### 3. Add two free API keys as secrets
Repo **Settings → Secrets and variables → Actions → New repository secret**,
once for each:

| Secret name | Where to get it | Used by |
|---|---|---|
| `FRED_API_KEY` | https://fredaccount.stlouisfed.org/apikeys (free account) | All FRED signals |
| `IPUMS_API_KEY` | Register at https://cps.ipums.org, then https://account.ipums.org/api_keys | Unemployment duration |
| `SEC_USER_AGENT` | Not a key: just the text `Kanary your-email@example.com` with your real email. The SEC asks automated tools to identify themselves. | Accenture revenue per employee |

The names must match exactly. Without the FRED key, the pipeline falls back
to FRED's keyless download, which tends to time out from GitHub's servers.

### 4. First run
**Actions** tab → **Update Kanary** → **Run workflow**. After that it runs
every Monday on its own. The first run backfills CPS data from 2015, which can
sit in the IPUMS queue for a while; later runs only request new months.

If the commit step fails with a permissions error:
**Settings → Actions → General → Workflow permissions → Read and write**.

---

## How it works

```
config/signals.yaml ──► pipeline/fetchers/*.py ──► data/signals/<id>.csv ──► pipeline/scoring.py ──► docs/data/dashboard.json ──► docs/ (website)
   what to fetch          one file per source        date, value              stress z-scores          one JSON file               reads the JSON
```

- **Fetchers** handle the messiness of each source. Every fetcher returns the
  same two columns: `date, value`. That contract is what makes signals plug-in.
- **Scoring** compares each signal with its own baseline ("normal") period and
  produces a **stress** score: standard deviations from normal, signed so that
  positive always means "moving the way the thesis predicts". 1 = Watch, 2 = Alert.
  Stage scores average their signals; the overall score averages the stages.
- **Weights.** Each signal has a `weight` in `config/signals.yaml` (1.0 clean,
  0.6 partly contaminated, 0.3 noisy or generic) with a `weight_reason`. They
  were set from how each signal is built, not from its readings; change them
  only on that basis, and decide before looking at new data. A signal counts
  at half weight while its baseline is provisional. Stage scores and the big
  number are weighted averages; the unweighted average is shown beside it.
- **Overall status follows the chain**: count stages at Watch or above from
  stage 1, stopping at the first calm one (no-data stages are skipped). Watch
  once it's lit through stage 3; Alert once it's lit through stage 5 or when
  two stages are at Alert. All thresholds are under `scoring` in the config.
- **Failures don't cascade.** If a source is down, its previous data is kept,
  the error is recorded in `data/fetch_status.json`, and the dashboard flags it.

Run it locally:
```bash
pip install -r requirements.txt pytest
python -m pytest -q                # offline tests
python -m pipeline.run             # fetch everything + rebuild
python -m pipeline.run --skip-fetch
python -m pipeline.run --only temp_help_employment
cd docs && python -m http.server   # then open http://localhost:8000
```

---

## Adding a signal

**If an existing fetcher fits, it's config only.** Two ready-made examples:

Labor's share of income (FRED), the macro version of the automation fingerprint:
```yaml
  - id: labor_share
    name: Labor share of income, nonfarm business
    stage: adoption
    fetcher: fred
    params: {series_id: PRS85006173}
    transform: none
    direction: lower_is_worse
    frequency: quarterly
    baseline: {start: 2010-01-01, end: 2019-12-31}
    units: "index"
    source_name: FRED (BLS)
    source_url: https://fred.stlouisfed.org/series/PRS85006173
    why: Falling labor share means more output is going to capital, not wages.
```

Unemployment duration for clerical jobs (the basket already exists in
`config/occupations.yaml`, and the CPS cache already has the data):
```yaml
  - id: clerical_unemployment_duration
    name: Unemployment duration, clerical support vs. everyone else
    stage: non_recovery
    fetcher: cps_unemployment_duration
    params: {basket: clerical_support, start_year: 2015, pool_months: 3}
    transform: none
    direction: higher_is_worse
    frequency: monthly
    baseline: {start: 2015-01-01, end: 2019-12-31}
    units: "ratio of mean weeks unemployed"
    source_name: IPUMS CPS
    source_url: https://cps.ipums.org/
    why: Same test as signal 7, for lower-paid office work.
```

**If no fetcher fits**, add a file to `pipeline/fetchers/`:
```python
from pipeline.core import fetcher, http_get

@fetcher("my_source")
def fetch_my_source(params, signal):
    ...                      # get the data
    return df[["date", "value"]]
```
It registers itself automatically. Point a config entry at `fetcher: my_source`.

---

## Hand-entered data

`data/manual/india_it_headcount.csv`: one row per company per date (fiscal
year-ends on March 31, plus recent quarters). Every row says where its number
came from; "derived" rows are computed from a closing figure and a reported
net addition, and "secondary" rows come from a data site rather than the
company. History has gaps (Wipro FY16–17, FY20, FY22–23; HCLTech FY15 and
FY18–20, FY23). That's fine: the score compares only companies present at
both ends of each year (`chain_link: true`), so a missing figure can't fake
a jump. Fill gaps whenever you come across the numbers. A date needs at
least two matched companies to count.

`data/manual/accenture_headcount.csv`: one row per quarter-end, from each
Accenture earnings release ("approximately X people"). Revenue is fetched
automatically from SEC filings; the score needs headcount for the same
quarter a year earlier, so quarterly scoring starts once a full year of
quarters is entered. Rows marked "secondary" were taken from a data site,
not Accenture itself; worth checking against the 10-K when you have time.

`data/manual/philippines_bpo_exports.csv`: annual, USD millions, 2014 on. The
value is World Bank total services exports (BX.GSR.NFSV.CD) times the share
from "communications, computer, etc." (BX.GSR.CMCP.ZS). That share covers
business process, computer, telecom, professional and technical services,
which is the outsourcing-heavy part; travel and transport are left out. The
World Bank adds each year's figure around mid-year. BSP's quarterly
balance-of-payments tables would be more current, but its site blocks
automated reading.

**Sparse signals and the baseline.** These two (and Accenture) have only 4–5
readings in 2015–2019. Normally fewer than 8 means "score against all history",
but here that would count 2023–25 shrinkage as normal. So each sets
`min_baseline_points: 4`: it keeps the pre-2020 window and counts at half
weight until more history is filled in.

Commit edits to these files and the next run picks them up.

---

## Judgment calls to revisit

- **Indeed baseline (signal 5).** Indeed data starts in Feb 2020, so the
  baseline is Jun 2020 to Nov 2022 (before ChatGPT launched). That window
  includes the 2021–22 tech hiring boom, which makes "normal" look high and
  volatile, so the signal is conservative: it takes a big drop to score high.
  Feb 2020 (= 100 by construction) is the only truly pre-AI, pre-pandemic point.
- **Profit–payroll gap (signal 1)** also widens early in ordinary recoveries.
  Read it next to the hiring signals.
- **Withheld tax (signal 8)** moves when withholding tables change after a tax
  law, not just when wages fall. Check for a policy change before reading a drop.
  The Treasury redesigned its daily statement in February 2023, so history
  before then comes from a different table. The two are stitched by date; the
  year-over-year readings that straddle the switch (Feb 2023 to Jan 2024) mix
  the two sources.
- **Mortgage delinquency (signal 9)** is a stand-in for "prime borrowers
  default first". The NY Fed's quarterly household debt report breaks
  delinquency down further and is the natural upgrade.
- **CPS occupation baskets** are in `config/occupations.yaml`. The run log
  warns if any code gets zero survey responses.
- **Thresholds** (1 = Watch, 2 = Alert) are in `config/signals.yaml` under `scoring`.
