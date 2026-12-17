"""Loblaw Companies careers scraper (Technology and Business Analytics, plus
tech/data titles anywhere).

careers.loblaw.ca moved to a **Paradox** career site by 2026-11-10
(applying goes through olivia.paradox.ai), read via the shared helper in
scrapers/paradox.py. It lists every Loblaw posting, ~3,900 of them, almost
all store and distribution jobs. The Workday sites this scraper used to
read (`myview.wd3.myworkdayjobs.com`, sites
`Loblaw-Digital_Careers_Carrieres` and `loblaw_careers`) both report 0
postings now, and `Careers` there only has a handful of store jobs.

- Scope: the `category` facet's "Technology" and "Business Analytics"
  values (22 postings on 2026-11-10: data engineers and scientists,
  software engineering managers, technical product managers), plus the
  helper's keyword searches, which find co-ops and analysts filed under
  "Business Support" or "Digital & Ecommerce".
"""

from .base import NormalizedJob
from .paradox import custom_field, scrape_paradox


def scrape() -> list[NormalizedJob]:
    return scrape_paradox(
        name="Loblaw",
        site="https://careers.loblaw.ca",
        categories=["Technology", "Business Analytics"],
        category_fn=lambda raw: custom_field(raw, "cf_job_family"),
    )
