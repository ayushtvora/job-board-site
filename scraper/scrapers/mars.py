"""Mars, Incorporated careers scraper, scoped to Canada + IT & Digital / Data jobs.

careers.mars.com, a Phenom front-end over Workday, via the shared helper in
scrapers/phenom.py. Until 2026-12-17 this read the Workday tenant behind it
(`mars.wd3.myworkdayjobs.com/External`), which has answered many requests
with a Cloudflare bot challenge since 2026-12-02.

- `?qcountry=Canada` filters on the server, and also matches postings whose
  Canadian location isn't the primary one (25 postings on 2026-12-17). All
  of them are read in one pass and scoped here by category, plus core
  titles in any category.
- Canadian postings are mostly sales, supply and plant roles around Bolton
  and Guelph, so 0 or 1 jobs is the expected result.
- `jobId` is the Workday req ID, the same external_id as before the move.
- Jobs link to Mars's own job page rather than `applyUrl`: that one is on
  Workday, where the description fetch is blocked.
"""

from .base import NormalizedJob, is_core_title
from .phenom import in_canada, scrape_phenom

CATEGORIES = {"IT & Digital", "Data, Analytics & Insights"}


def scrape() -> list[NormalizedJob]:
    return scrape_phenom(
        name="Mars",
        list_url="https://careers.mars.com/global/en/search-results",
        params={"qcountry": "Canada"},
        job_url_template="https://careers.mars.com/global/en/job/{job_id}",
        platform="Workday",
        job_filter=_in_scope,
        all_jobs=True,
    )


def _in_scope(raw: dict) -> bool:
    categories = {raw.get("category"), *(raw.get("multi_category") or [])}
    return in_canada(raw) and (bool(categories & CATEGORIES) or is_core_title(raw["title"]))
