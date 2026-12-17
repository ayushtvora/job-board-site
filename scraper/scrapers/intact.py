"""Intact Financial careers scraper, scoped to Canada + Technology.

careers.intactfc.com, a Paradox site over Workday, via the shared helper in
scrapers/paradox.py. Until 2026-12-17 this read the Workday tenant behind it
(`intactfc.wd3.myworkdayjobs.com/intactfc`), which has answered with a
Cloudflare bot challenge since 2026-12-02.

- The whole site is 145 postings (2026-12-17), so it's read in one pass and
  scoped here: the "Technology" category (50 of them), plus core titles in
  any category.
- 9 postings are in Hong Kong, so a Canadian location is required.
- `reference` is the Workday req ID, the same external_id as before the move.
- Some titles are French-only, straight from the source. Asking the API for
  French postings returns the same 145.
"""

from .base import NormalizedJob, is_core_title
from .paradox import custom_field, scrape_paradox

CATEGORY = "Technology"


def scrape() -> list[NormalizedJob]:
    return scrape_paradox(
        name="Intact",
        site="https://careers.intactfc.com",
        category_fn=_category,
        job_filter=_in_scope,
        fetch_posted_dates=True,
    )


def _category(raw: dict) -> str | None:
    return custom_field(raw, "cf_category")


def _in_scope(raw: dict) -> bool:
    in_canada = any(location.get("country") == "Canada" for location in raw.get("locations") or [])
    return in_canada and (_category(raw) == CATEGORY or is_core_title(raw["title"]))
