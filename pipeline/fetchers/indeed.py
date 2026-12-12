"""Indeed Hiring Lab job postings index, by occupational category.
Each category is indexed to 100 on 1 Feb 2020."""
import io

import pandas as pd

from pipeline.core import fetcher, http_get, load_occupations, log

INDEED_URL = ("https://raw.githubusercontent.com/hiring-lab/job_postings_tracker/"
              "master/US/job_postings_by_sector_US.csv")


@fetcher("indeed_basket_ratio")
def fetch_indeed_basket_ratio(params: dict, signal: dict) -> pd.DataFrame:
    """Average index of one basket of categories divided by another, x 100,
    as weekly averages."""
    baskets = load_occupations()["indeed"]
    exposed = baskets[params["basket"]]
    comparison = baskets[params["comparison"]]
    variable = params.get("variable", "total postings")

    df = pd.read_csv(io.StringIO(http_get(INDEED_URL).text), parse_dates=["date"])
    df = df[df["variable"] == variable]

    found = set(df["display_name"].unique())
    for name in exposed + comparison:
        if name not in found:
            log.warning("Indeed category not found (renamed?): %s", name)

    wide = df.pivot_table(index="date", columns="display_name",
                          values="indeed_job_postings_index")
    ratio = (wide[[c for c in exposed if c in wide]].mean(axis=1)
             / wide[[c for c in comparison if c in wide]].mean(axis=1) * 100)
    weekly = ratio.resample("W-FRI").mean().dropna()
    return weekly.rename("value").reset_index()
