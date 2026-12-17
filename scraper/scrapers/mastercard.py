"""Mastercard careers scraper, scoped to Canada + engineering / data / security.

careers.mastercard.com, a Phenom front-end over Workday, via the shared
helper in scrapers/phenom.py. Until 2026-12-17 this read the Workday tenant
behind it (`mastercard.wd1.myworkdayjobs.com/CorporateCareers`), which has
answered with a Cloudflare bot challenge since 2026-12-02.

- `?qcountry=Canada` filters on the server, and also matches postings whose
  Canadian location isn't the primary one (27 postings on 2026-12-17). All
  of them are read in one pass and scoped here by category, plus core
  titles in any category (the software internships are under "Other").
- `jobId` is the Workday req ID, the same external_id as before the move.
- Locations read "North York, Canada, M2N 6N5", with no province.
- Jobs link to Mastercard's own job page rather than `applyUrl`: that one is
  on Workday, where the description fetch is blocked. Closed postings
  return 410.
"""

from .base import NormalizedJob, is_core_title
from .phenom import in_canada, scrape_phenom

CATEGORIES = {"Engineering", "AI & Data", "Cyber and Corporate Security"}


def scrape() -> list[NormalizedJob]:
    return scrape_phenom(
        name="Mastercard",
        list_url="https://careers.mastercard.com/us/en/search-results",
        params={"qcountry": "Canada"},
        job_url_template="https://careers.mastercard.com/us/en/job/{job_id}",
        platform="Workday",
        job_filter=_in_scope,
        all_jobs=True,
    )


def _in_scope(raw: dict) -> bool:
    categories = {raw.get("category"), *(raw.get("multi_category") or [])}
    return in_canada(raw) and (bool(categories & CATEGORIES) or is_core_title(raw["title"]))
