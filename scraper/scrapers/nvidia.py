"""Nvidia careers scraper, scoped to Canada + engineering.

jobs.nvidia.com, an Eightfold front-end over Workday, via the shared helper
in scrapers/eightfold.py. Until 2026-12-17 this read the Workday tenant
behind it (`nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite`), which
has answered with a Cloudflare bot challenge since 2026-12-02.

- `location=Canada` filters on the server (17 postings on 2026-12-17).
- `department` is a fine-grained job family ("Engineer, Verification",
  "Architect, Solutions", "Intern"), not Workday's "Engineering" group, so
  scope is the "Engineer, ..." and "Architect, ..." families (minus the
  customer-facing Solutions Architects, which weren't in that group) and
  any title with "engineer" ("Manager, Performance Engineering" is under
  "Product Perf Lab"). The helper keeps core titles as well, which covers
  the software and deep learning internships.
- `displayJobId` is the Workday req ID, the same external_id as before the
  move, and `postedTs` matches the dates Workday gave.
"""

import re

from .base import NormalizedJob
from .eightfold import scrape_eightfold

DEPARTMENT_PATTERN = re.compile(r"^(?:Engineer\b|Architect\b(?!, Solutions))")


def scrape() -> list[NormalizedJob]:
    return scrape_eightfold(
        name="Nvidia",
        base_url="https://jobs.nvidia.com",
        domain="nvidia.com",
        job_filter=_in_scope,
    )


def _in_scope(raw: dict) -> bool:
    return bool(DEPARTMENT_PATTERN.search(raw.get("department") or "")) or "engineer" in (raw.get("name") or "").lower()
