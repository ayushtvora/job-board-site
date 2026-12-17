"""Accenture careers scraper (Canada / technology "Area of Work" groups).

accenture.com's own job search, over Workday. Until 2026-12-17 this read the
Workday tenant behind it (`accenture.wd103.myworkdayjobs.com/AccentureCareers`),
which has answered with a Cloudflare bot challenge since 2026-12-02.

- The search page calls `POST /api/accenture/elastic/findjobs`, a multipart
  form that plain httpx can send (no cookies or tokens). `jobCountry=Canada`
  filters on the server, `startIndex` is an offset, and `sortBy=1` is
  newest first.
- 226 Canadian postings on 2026-12-17, 80 of them "Accenture Construct"
  construction-management roles with no job family. Scope is
  `jobFamilyGroup`: Software Engineering, AI & Data, Technology &
  Information Architectures, Engineering & Networks, Information Technology
  Operations, plus core titles in any group. "Business & Technology
  Integration" is left out; it's mostly functional SAP/ServiceNow
  consulting.
- `requisitionId` is the Workday req ID, the same external_id as before the
  move. The description is inline (HTML), in two fields.
- `updateDate` is the only date, and it's what the site's own "Posted N days
  ago" counts from. It moves when a posting is refreshed, so it can be
  later than the date Workday gave.
- A closed posting's page redirects to the search page.
"""

import logging

import httpx

from .base import NormalizedJob, clean_description, is_core_title

logger = logging.getLogger(__name__)

SITE = "https://www.accenture.com"
API_URL = f"{SITE}/api/accenture/elastic/findjobs"
LOCALE = "ca-en"
JOB_FAMILY_GROUPS = {
    "Software Engineering",
    "AI & Data",
    "Technology & Information Architectures",
    "Engineering & Networks",
    "Information Technology Operations",
}
PAGE_SIZE = 50
MAX_PAGES = 20
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept": "application/json",
    "Referer": f"{SITE}/{LOCALE}/careers/jobsearch",
}
# The form the search page sends, apart from startIndex.
FORM = {
    "maxResultSize": str(PAGE_SIZE),
    "jobKeyword": "",
    "jobCountry": "Canada",
    "jobLanguage": "en",
    "countrySite": LOCALE,
    "sortBy": "1",
    "searchType": "vectorSearch",
    "enableQueryBoost": "true",
    "minScore": "0.6",
    "getFeedbackJudgmentEnabled": "true",
    "useCleanEmbedding": "true",
    "score": "true",
    "totalHits": "true",
    "debugQuery": "false",
    "jobFilters": "[]",
}


def scrape() -> list[NormalizedJob]:
    postings: dict[str, dict] = {}
    total = 0
    with httpx.Client(timeout=30, headers=HEADERS) as client:
        for page in range(MAX_PAGES):
            form = {**FORM, "startIndex": str(page * PAGE_SIZE)}
            # (None, value) makes httpx send plain multipart form fields.
            response = client.post(API_URL, files={key: (None, value) for key, value in form.items()})
            response.raise_for_status()
            payload = response.json()
            total = max(total, payload["totalHits"]["total"])
            for raw in payload["data"] or []:
                postings[raw["requisitionId"]] = raw
            if not payload["data"] or (page + 1) * PAGE_SIZE >= total:
                break
    # Accenture always has Canadian postings, so none at all means the API
    # changed; returning a partial list would delete the jobs it missed.
    if not total or len(postings) < total * 0.9:
        raise RuntimeError(f"Accenture: read only {len(postings)} of {total} postings")

    jobs = [_normalize(raw) for raw in postings.values() if _in_scope(raw)]
    logger.info("Accenture: fetched %d jobs (of %d Canadian postings)", len(jobs), total)
    return jobs


def _in_scope(raw: dict) -> bool:
    groups = set(raw.get("jobFamilyGroup") or [])
    return raw.get("country") == "Canada" and (bool(groups & JOB_FAMILY_GROUPS) or is_core_title(raw["title"]))


def _normalize(raw: dict) -> NormalizedJob:
    return {
        "external_id": raw["requisitionId"],
        "title": raw["title"].strip(),
        "url": raw["jobDetailUrl"].replace("{0}", LOCALE),
        "location": "; ".join(raw.get("location") or []) or "Canada",
        "category": " / ".join(raw.get("jobFamilyGroup") or []) or "Technology",
        "posted_date": (raw.get("updateDate") or "")[:10] or None,
        "platform": "Workday",
        "description": clean_description((raw.get("jobDescription") or "") + (raw.get("qualification") or "")),
    }
