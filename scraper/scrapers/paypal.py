"""PayPal careers scraper, scoped to Canada + technology.

paypal.eightfold.ai, an Eightfold front-end over Workday, via the shared
helper in scrapers/eightfold.py. Until 2026-12-17 this read the Workday
tenant behind it (`paypal.wd1.myworkdayjobs.com/jobs`), which has answered
with a Cloudflare bot challenge since 2026-12-02.

- `location=Canada` filters on the server. It had 1 posting on 2026-12-17,
  a non-tech one in Toronto, so 0 jobs is the expected result for now.
- `department` is the job category ("Software Engineering", "Data Science",
  "Cybersecurity Risk", ...), matched by keyword here.
- `displayJobId` is the Workday req ID ("R0139543").
"""

import re

from .base import NormalizedJob
from .eightfold import scrape_eightfold

DEPARTMENT_PATTERN = re.compile(r"engineering|\bdata\b|cybersecurity|enterprise systems", re.IGNORECASE)


def scrape() -> list[NormalizedJob]:
    return scrape_eightfold(
        name="PayPal",
        base_url="https://paypal.eightfold.ai",
        domain="paypal.com",
        job_filter=lambda raw: bool(DEPARTMENT_PATTERN.search(raw.get("department") or "")),
    )
