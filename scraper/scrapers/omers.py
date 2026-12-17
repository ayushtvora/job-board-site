"""OMERS careers scraper, scoped to Canada + Information Technology / reporting.

careers.omers.com, a Phenom front-end over Workday, via the shared helper in
scrapers/phenom.py. Until 2026-12-17 this read the Workday tenant behind it
(`omers.wd3.myworkdayjobs.com/OMERS_External`), which has answered with a
Cloudflare bot challenge since 2026-12-02.

- The whole site is only 39 postings (2026-12-17; 2 of them in London, UK),
  so all of them are read in one pass and scoped here: the "Information
  Technology" category, plus core titles in any category.
- Workday's "Analytics and Reporting" job family isn't a category on this
  site (its "Investment Reporting Analyst" is under "Investments"), so
  reporting titles are kept too.
- `jobId` is the Workday req ID, the same external_id as before the move.
- Jobs link to OMERS's own job page rather than `applyUrl`: that one is on
  Workday, where the description fetch is blocked. Closed postings return 410.
"""

import re

from .base import NormalizedJob, is_core_title
from .phenom import in_canada, scrape_phenom

CATEGORY = "Information Technology"
REPORTING_TITLE_PATTERN = re.compile(r"\breporting\b", re.IGNORECASE)


def scrape() -> list[NormalizedJob]:
    return scrape_phenom(
        name="OMERS",
        list_url="https://careers.omers.com/ca/en/search-results",
        job_url_template="https://careers.omers.com/ca/en/job/{job_id}",
        platform="Workday",
        job_filter=_in_scope,
        all_jobs=True,
    )


def _in_scope(raw: dict) -> bool:
    title = raw["title"]
    categories = {raw.get("category"), *(raw.get("multi_category") or [])}
    return in_canada(raw) and (
        CATEGORY in categories or is_core_title(title) or bool(REPORTING_TITLE_PATTERN.search(title))
    )
