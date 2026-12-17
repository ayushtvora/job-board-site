"""Citi careers scraper (Canada, Technology and analytics categories).

jobs.citi.com, a Radancy TalentBrew site (org ID `287`) over Workday, via
the shared helper in scrapers/talentbrew.py. Until 2026-12-17 this read the
Workday tenant behind it (`citi.wd5.myworkdayjobs.com`, site `2`), which has
answered with a Cloudflare bot challenge since 2026-12-02.

- 174 Canadian postings on 2026-12-17, almost all Mississauga, Citi's
  Canadian tech hub. Category facets: "Technology" = `19627` (136 of them),
  "Decision Management" (Citi's analytics/modelling family) = `19607`,
  "Data Governance" = `8295216`.
- The listing only has TalentBrew's own job ID. The Workday req ID, which
  existing rows use as external_id, is on each job page, so every kept
  job's page is loaded (`read_job_pages`), along with its date, locations
  and description.
"""

from .base import NormalizedJob
from .talentbrew import scrape_talentbrew


def scrape() -> list[NormalizedJob]:
    return scrape_talentbrew(
        name="Citi",
        base_url="https://jobs.citi.com",
        org_id="287",
        category_ids=["19627", "19607", "8295216"],
        category_label="Technology",
        platform="Workday",
        read_job_pages=True,
    )
