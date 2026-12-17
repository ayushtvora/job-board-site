"""Allstate Canada careers scraper (Canada, Technology and data / actuarial).

www.allstate.jobs, a Symphony Talent "CWS" site over Workday. Until
2026-12-17 this read the Workday tenant behind it
(`allstate.wd5.myworkdayjobs.com/allstate_careers`), which has answered with
a Cloudflare bot challenge since 2026-12-02.

- The site's search calls an open JSON API:
  `GET https://jobsapi-internal.m-cloud.io/api/job?Organization=2030
  &facet[]=primary_country:CA&Limit=100&offset=1`. `offset` is 1-based. The
  org ID is in the page's `cws_opts`. (careers.td.com runs the same
  software, but its org 1927 has no jobs.)
- 86 Canadian postings on 2026-12-17, mostly agency sales. Scope is the
  "Technology" and "Data, Research, & Strategy" categories, plus core
  titles in any category. Titles about claims are left out of the latter:
  in "Senior Claim Advisor BI", BI is bodily injury.
- `ref` is the Workday req ID, the same external_id as before the move. The
  description is inline (HTML), and `open_date` matches Workday's date.
"""

import logging
import re

import httpx

from .base import NormalizedJob, clean_description, is_core_title

logger = logging.getLogger(__name__)

API_URL = "https://jobsapi-internal.m-cloud.io/api/job"
ORGANIZATION_ID = "2030"
CATEGORIES = {"Technology", "Data, Research, & Strategy"}
CLAIMS_TITLE_PATTERN = re.compile(r"\bclaims?\b", re.IGNORECASE)
PAGE_SIZE = 100
MAX_PAGES = 20
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept": "application/json",
}


def scrape() -> list[NormalizedJob]:
    postings: dict[str, dict] = {}
    total = 0
    with httpx.Client(timeout=30, headers=HEADERS) as client:
        for page in range(MAX_PAGES):
            response = client.get(
                API_URL,
                params={
                    "Organization": ORGANIZATION_ID,
                    "facet[]": "primary_country:CA",
                    "Limit": PAGE_SIZE,
                    "offset": page * PAGE_SIZE + 1,
                },
            )
            response.raise_for_status()
            payload = response.json()
            total = max(total, payload["totalHits"] or 0)
            for raw in payload["queryResult"] or []:
                postings[raw["ref"]] = raw
            if not payload["queryResult"] or (page + 1) * PAGE_SIZE >= total:
                break
    # There are always agency sales postings, so none at all means the API
    # changed; returning a partial list would delete the jobs it missed.
    if not total or len(postings) < total * 0.9:
        raise RuntimeError(f"Allstate: read only {len(postings)} of {total} postings")

    jobs = [_normalize(raw) for raw in postings.values() if _in_scope(raw)]
    logger.info("Allstate: fetched %d jobs (of %d Canadian postings)", len(jobs), total)
    return jobs


def _in_scope(raw: dict) -> bool:
    title = raw["title"]
    return raw.get("primary_country") == "CA" and (
        raw.get("primary_category") in CATEGORIES
        or (is_core_title(title) and not CLAIMS_TITLE_PATTERN.search(title))
    )


def _normalize(raw: dict) -> NormalizedJob:
    location = ", ".join(part for part in (raw.get("primary_city"), raw.get("primary_state"), "Canada") if part)
    if raw.get("location_type") == "Remote" and "remote" not in location.lower():
        location += "; Remote"
    return {
        "external_id": raw["ref"],
        "title": raw["title"].strip(),
        "url": raw["url"],
        "location": location,
        "category": raw.get("primary_category") or "Technology",
        "posted_date": (raw.get("open_date") or "")[:10] or None,
        "platform": "Workday",
        "description": clean_description(raw.get("description")),
    }
