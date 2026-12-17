"""Shared helper for Paradox career sites (Loblaw, Intact).

Assets come from cdn.sites.paradox.ai. The job list page is server-rendered
but ignores filter params in its URL; filtering goes through the JSON API
the page itself calls: `POST /api/get-jobs?page_number=N&page_size=10` with
`filter[category][0]=...` or `keyword=...`, and the body
`{"site_available_languages": ["en"]}`.

- The API needs the cookies set by first loading `/jobs`. `page_size` is
  capped at 10.
- `categories` filters on the server, and then each of
  `base.CORE_SEARCH_TERMS` gets a keyword search keeping `is_core_title`
  titles. Those results are sorted by relevance, so paging stops at the
  first page without one. With `categories=None` the whole site is read
  once instead, and `job_filter` sets the scope.
- `reference` is the req ID of the ATS behind the site (Workday for both),
  used as external_id. The description is inline (HTML).
- The listing has no posted date, but job pages have one in their
  schema.org JSON-LD; `fetch_posted_dates` loads each kept job's page for
  it. A page that fails only leaves that job without a new date (db.py
  keeps a stored one).
- **The API sometimes answers 200 with no jobs and `totalJob: 0`** for a
  page that has some (about 1 request in 10 on 2026-12-17, on both sites),
  so an empty page is retried. If a listing page stays empty, or the
  listing comes up short, the scrape raises, because a partial list would delete the jobs it missed.
"""

import logging
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import httpx

from .base import CORE_SEARCH_TERMS, NormalizedJob, clean_description, is_core_title

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept": "application/json",
}
PAGE_SIZE = 10  # the API's maximum
MAX_PAGES = 50
# The listing passes raise below this share of the API's own total. Not
# 100%: a posting can shift between pages while they're being read.
MIN_READ_SHARE = 0.9
# Pauses before re-requesting a page that came back empty.
EMPTY_PAGE_BACKOFF_SECONDS = (1, 3, 10)
# Kept low: Intact briefly answered 403 after heavy testing (2026-12-17).
DATE_WORKERS = 2
DATE_POSTED_PATTERN = re.compile(r'"datePosted"\s*:\s*"(\d{4}-\d{2}-\d{2})')


def scrape_paradox(
    *,
    name: str,
    site: str,
    categories: list[str] | None = None,
    category_fn: Callable[[dict], str | None],
    job_filter: Callable[[dict], bool] | None = None,
    fetch_posted_dates: bool = False,
) -> list[NormalizedJob]:
    """`category_fn(raw)` reads the per-job category (see `custom_field`)."""
    jobs: dict[str, NormalizedJob] = {}
    with httpx.Client(timeout=30, headers=HEADERS, follow_redirects=True) as client:
        # Sets the cookies the API requires.
        client.get(f"{site}/jobs").raise_for_status()

        def fetch_page(params: list[tuple[str, str]], page: int) -> dict:
            for backoff in (*EMPTY_PAGE_BACKOFF_SECONDS, None):
                response = client.post(
                    f"{site}/api/get-jobs",
                    params=[("page_number", str(page)), ("page_size", str(PAGE_SIZE)), *params],
                    json={"site_available_languages": ["en"]},
                    headers={"Origin": site, "Referer": f"{site}/jobs"},
                )
                response.raise_for_status()
                payload = response.json()
                if payload["jobs"] or backoff is None:
                    return payload
                time.sleep(backoff)
            raise AssertionError("unreachable")

        def scrape_pass(params: list[tuple[str, str]], keyword_only: bool) -> None:
            read: set[str] = set()
            total = 0
            for page in range(1, MAX_PAGES + 1):
                payload = fetch_page(params, page)
                page_jobs = payload["jobs"]
                total = max(total, payload["totalJob"])
                if not page_jobs and not keyword_only:
                    raise RuntimeError(f"{name}: listing page {page} stayed empty (total {total})")
                for raw in page_jobs:
                    read.add(raw["reference"])
                    if keyword_only and not is_core_title(raw["title"]):
                        continue
                    if job_filter is not None and not job_filter(raw):
                        continue
                    job = _normalize(raw, site, "Keyword search" if keyword_only else category_fn(raw) or name)
                    jobs.setdefault(job["external_id"], job)
                if page * PAGE_SIZE >= total or (
                    keyword_only and not any(is_core_title(raw["title"]) for raw in page_jobs)
                ):
                    break
            else:
                logger.warning("%s scrape of %s hit MAX_PAGES=%d", name, params, MAX_PAGES)
            if not keyword_only and len(read) < total * MIN_READ_SHARE:
                raise RuntimeError(f"{name}: read only {len(read)} of {total} postings")

        scrape_pass([(f"filter[category][{i}]", category) for i, category in enumerate(categories or [])], keyword_only=False)
        if categories:
            for term in CORE_SEARCH_TERMS:
                scrape_pass([("keyword", term)], keyword_only=True)

        if fetch_posted_dates:

            def set_posted_date(job: NormalizedJob) -> None:
                try:
                    response = client.get(job["url"], headers={"Accept": "text/html"})
                    response.raise_for_status()
                except httpx.HTTPError as exc:
                    logger.warning("%s: no posted date for %s: %s", name, job["external_id"], exc)
                    return
                match = DATE_POSTED_PATTERN.search(response.text)
                job["posted_date"] = match.group(1) if match else None

            with ThreadPoolExecutor(max_workers=DATE_WORKERS) as pool:
                list(pool.map(set_posted_date, jobs.values()))

    logger.info("%s: fetched %d jobs", name, len(jobs))
    return list(jobs.values())


def custom_field(raw: dict, key: str) -> str | None:
    return next((field["value"] for field in raw.get("customFields") or [] if field.get("cfKey") == key), None)


def _normalize(raw: dict, site: str, category: str) -> NormalizedJob:
    places = []
    for location in raw.get("locations") or []:
        place = ", ".join(part for part in (location.get("city"), location.get("state"), location.get("country")) if part)
        if place and place not in places:
            places.append(place)
    return {
        "external_id": raw["reference"],
        "title": raw["title"],
        "url": f"{site}/{raw['originalURL'].lstrip('/')}",
        "location": "; ".join(places),
        "category": category,
        "posted_date": None,
        "platform": "Paradox",
        "description": clean_description(raw.get("description")),
    }
