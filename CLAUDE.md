# Job Board Site

A personal tool that scrapes corporate career pages for job listings in specific
fields (software, plus data roles: data scientist/engineer/analyst, analytics,
BI), stores them in Postgres, and displays them in a web table where each job
has a persistent "Applied?" checkbox — so I can track which jobs I've already
applied to without re-checking manually every time I revisit the site.

This is a single-user personal tool deployed on my own server. The app itself
has no login/auth logic — access is gated at the network layer by Cloudflare
Access in front of the deployment (see Deployment section).

## Architecture

Three containers, orchestrated with Docker Compose:

1. **web** — Next.js (TypeScript, App Router) app. Serves the UI (job table)
   and the API routes that read jobs / toggle "applied" state. Talks to Postgres
   directly (via Prisma).
2. **db** — PostgreSQL. Single source of truth for scraped jobs and applied state.
3. **scraper** — Python service (Playwright for JS-rendered career sites, plus
   BeautifulSoup/httpx for simpler static ones). Runs continuously with an
   internal scheduler (not host cron) that kicks off a scrape on an interval
   (e.g. daily). Writes directly to Postgres.

Rationale: Next.js keeps UI+API in one deployable unit (simple on a personal
server). Python was chosen for the scraper because of its scraping ecosystem
(Playwright/BeautifulSoup), and because scraping logic is naturally
per-company/isolated, so it doesn't need to share code with the web app.

## Database schema (planned)

```
companies
  slug          text PK          -- e.g. "rbc"
  name          text             -- e.g. "RBC"
  sectors       text[] default {Other} -- company groups for the UI's
                                  -- Sector filter, e.g. {Big Tech, AI};
                                  -- main group first, a second only
                                  -- when a good share of its roles fit
                                  -- it. Set in the migration that adds
                                  -- the company
  referral      boolean default false -- I have a referral here: its jobs
                                  -- rank higher (see "Referrals" under
                                  -- Job descriptions and relevance score)

jobs
  id            serial PK
  company_id    text FK -> companies.slug
  external_id   text             -- job ID/slug from the source site
  title         text
  url           text
  location      text
  category      text             -- e.g. "Technology, Analytics & Research"
  posted_date   date null        -- if the source site exposes it; null means
                                  -- it doesn't. The API/UI never show a blank
                                  -- date though — see "Posted date fallback"
                                  -- below.
  first_seen_at timestamptz      -- set on first insert
  last_seen_at  timestamptz      -- updated every time a scrape still finds it
  is_active     boolean          -- false once a scrape run no longer finds it
  applied       boolean default false
  applied_at    timestamptz null
  will_apply    boolean default true
  platform      text             -- ATS platform, e.g. "Workday", "Eightfold"
                                  -- set by the scraper, used as the link text
                                  -- in the UI instead of the raw URL
  field         text default 'Software' -- "Software" or "Data", set by the
                                  -- scraper from the title (see "Data
                                  -- roles" below); the UI's Field filter
  cities        text[] default {} -- Canadian cities in `location`, plus
                                  -- "Remote", set by the scraper
                                  -- (base.job_cities); the UI's Location
                                  -- column and City filter
  description   text null        -- plain text, set by the scraper (inline
                                  -- or by scraper/descriptions.py); see
                                  -- "Job descriptions and relevance score"
  description_attempts int default 0 -- failed description fetches; the
                                  -- scraper stops trying at 3
  score         int null         -- 0-100 relevance to my resume, set by
                                  -- the web app's scoring worker
  score_reason  text null        -- one sentence from the model
  matched_skills text[] default {} -- posting's skills my resume shows
  missing_skills text[] default {} -- posting's skills my resume lacks
  score_basis   text null        -- "description", or "title" when there
                                  -- was no description
  score_key     text null        -- hash of resume + model + prompt version
                                  -- the score came from
  scored_at     timestamp null
  score_priority float null      -- scoring queue order: a cheap local
                                  -- estimate of the score, set by the
                                  -- web app (src/lib/scoring/priority.ts)
  priority_key  text null        -- resume + heuristic version it came from

  unique (company_id, external_id)

resumes                          -- the resume per jobs.field, written by
  field         text PK          -- the scoring worker ("Software"/"Data")
  text          text             -- plain text converted from the LaTeX
  hash          text
  fetched_at    timestamp

scoring_state                    -- single row (id = 1)
  id            int PK
  last_error    text null        -- the scoring worker's last error, shown
  last_error_at timestamp null   -- in the UI until a later score succeeds

scrape_runs
  id            serial PK
  company_id    text FK -> companies.slug
  started_at    timestamptz
  finished_at   timestamptz null   -- null while a run is in progress
  status        text               -- "success" | "error"
  error_message text null          -- set when status = "error"
```

Scraper behavior:
- Upsert on `(company_id, external_id)`. Never overwrite `applied`,
  `applied_at`, `will_apply` or the `score*` / `*_skills` columns on
  upsert — those are only ever changed by the web app. Conversely, the web
  app never writes `description` or `description_attempts`.
- On each scrape run, for jobs not seen this run (i.e. `last_seen_at` wasn't
  updated):
  - If `applied = true`, keep the row but set `is_active = false` — preserves
    applied history even after the listing closes.
  - If `applied = false`, delete the row — no reason to keep a stale listing
    I never applied to.
- Each company gets its own scraper module (e.g. `scrapers/rbc.py`) implementing
  a shared interface (return a list of normalized job dicts); a runner loops
  over configured company scrapers. One company's scraper raising an error
  must not stop the runner from scraping the remaining companies — catch and
  isolate failures per company.
- If a source site doesn't expose a stable job ID, the scraper must make one
  up itself (e.g. a hash of title + location, or a slug derived from the job
  URL) rather than leaving `external_id` blank. It must be **deterministic**
  across runs for the same job — a random or run-dependent ID would break the
  `(company_id, external_id)` upsert match and create duplicate rows every
  scrape instead of updating `last_seen_at` on the existing one.
- Every company's scope is its software/tech roles (below) **plus its
  data roles**, wherever they sit on the site; see "Data roles" under
  Shared ATS helpers.
- `category` is free text straight from the source site — no normalization
  across companies is needed (a "Technology" category at one company doesn't
  need to line up with another's naming).
- Every run, per company, writes a `scrape_runs` row: `status = "success"` on
  a normal completion, or `status = "error"` with `error_message` set if the
  scraper raised. This is how the web app surfaces scrape failures (see
  Default view below) without the scraper and web app calling each other
  directly.

## Default view (UI)

The main table, in column order:

| Score | Company | Job Title | Location | Link | Posted Date | Applied | Will Apply |
|---|---|---|---|---|---|---|---|

- **Score** is `jobs.score`, coloured by band (70+ good, 50-69 stretch,
  under 50 weak), with `score_reason` on hover. "~" before it means it was
  scored from the title alone; "–" means not scored yet. Clicking the
  **Score** or **Posted Date** header sorts by it (again to flip the
  direction; unscored jobs always last; back to page 1). The table opens
  sorted by Score, highest first (the default sort below). A line above the
  table shows "Scored X of Y jobs" and the scoring worker's last error.
  Next to "Last run", the page shows how many new jobs the last scan
  found (`GET /api/new-jobs`), loaded on page load and
  when a scan finishes, not polled; and how many jobs I applied to in the
  past 24 hours and 7 days (`GET /api/applied-counts`), loaded on page
  load and after each Applied checkbox change.
- Clicking a row (anywhere but its link or checkboxes) opens a panel under
  it with the score reason, matched and missing skills, and the
  description, loaded from `GET /api/jobs/:id`.
- **Location** shows `jobs.cities` (the first 3, then "+N more", with the
  raw `location` on hover), or the raw `location` when it names no city
  (e.g. just "Canada").
- The job ID (`jobs.external_id`) isn't a column; it's shown at the top
  of the row's detail panel.
- The table shows 50 jobs per page (paged client-side, with the total
  count above it); changing a filter goes back to page 1. Long titles and
  locations are clamped to two lines, with the full text on hover.
- **Link** renders as a hyperlink to `jobs.url`, with link text set to
  `jobs.platform` (e.g. "Workday") instead of the raw URL.
- **Applied** and **Will Apply** render as checkboxes, editable inline; each
  edit fires the `PATCH /api/jobs/:id` call (see API contract below).
- **Posted date fallback**: when `posted_date` is null, the displayed date
  (and the `postedDate` field in the API response) falls back to
  `first_seen_at` instead — the date the job was first scraped is the best
  available proxy for when it was posted, so this column is never blank.
  `posted_date` itself in the database is untouched by this; the fallback is
  applied only where the value is displayed/returned.

Default sort (changed 2026-11-10): **`score` descending**, then
`score_priority` descending (the scoring queue's local estimate, which
breaks ties and orders jobs not scored yet), then **effective** posted date
descending (most recent first — using the same `posted_date` /
`first_seen_at` fallback as the displayed column), then `company`
ascending, then `job_title` ascending. Jobs without a score, or a priority,
come after those with one. The table starts with the Score header sorted
▼; clicking Posted Date sorts by date instead.

Default filter (applied automatically, no user action needed): show only rows
where `is_active = true AND applied = false AND will_apply = true`. In other
words, the default view is "open listings I haven't applied to and still
intend to." Rows that fall out of this filter aren't deleted (unless the
delete-on-scrape rule above already removed them) — they just aren't shown
here.

"Show hidden jobs" toggle: a single UI control that, when on, also includes
rows that are hidden because they're expired (`is_active = false`) or already
applied to (`applied = true`) — i.e. it drops the `is_active`/`applied`
conditions from the filter but still respects `will_apply = true`. Jobs with
`will_apply = false` aren't considered "hidden" in this sense and stay out of
scope for now (a separate "show everything" view can cover those later if
needed).

Filter bar (alongside "Show hidden jobs"; all combine with AND):
- **Field**: all / Software / Data, on `jobs.field`.
- **Posted**: any time / past 24 hours / past week / past month, on the
  *effective* posted date (same fallback as the column), compared by
  calendar date since `posted_date` has no time. So "past 24 hours" means
  dated today or yesterday.
- **Sector**: any of `companies.sectors`. Picking one narrows the Company dropdown
  to that sector's companies.
- **Company**: a single company.
- **City**: one of `jobs.cities`; a job listing several cities matches
  any of them.

Scrape error banner: the UI checks scrape status (see `GET /api/scrape-status`
below) and shows a dismissible popup/banner if any company's most recent
scrape run has `status = "error"`, naming the company so a broken scraper for
one company doesn't get missed just because others are still succeeding.

## API contract

Both routes live in the Next.js app (`web`), backed by Prisma.

**`GET /api/jobs`**
- Returns the job list, sorted by the default sort order above. Default query
  (no params) applies the default filter above and includes all default-view
  columns.
- `showHidden=true` drops the `is_active`/`applied` conditions from the
  filter (still respecting `will_apply = true`), per the "Show hidden jobs"
  toggle above.
- Filter bar params: `field=Software|Data`, `postedWithin=<days>`
  (effective posted date within the last N calendar days),
  `sector=<one of companies.sectors>`, `company=<companies.slug>`, and
  `city=<one of jobs.cities>`.
- Optional query params (future-friendly, not required for v1):
  `is_active`, `applied`, `will_apply` to override the default filter
  further, e.g. for a later "show everything" view.
- Response: JSON array of jobs, each shaped like:
  ```json
  {
    "id": 123,
    "company": "RBC",
    "title": "Software Developer",
    "externalId": "R-00012345",
    "location": "TORONTO, Ontario, Canada; MONTRÉAL, Quebec, Canada",
    "cities": ["Toronto", "Montreal"],
    "url": "https://jobs.rbc.com/...",
    "platform": "Workday",
    "field": "Software",
    "postedDate": "2026-09-10",
    "applied": false,
    "willApply": true,
    "score": 82,
    "modelScore": 82,
    "referral": false,
    "scoreReason": "Strong match on Java and SQL at a new-grad level.",
    "scoreBasis": "description"
  }
  ```
  `score` includes the referral bonus (and sorts by it); `modelScore` is
  `jobs.score` as the model gave it.
  `postedDate` is always a date string, never `null` — see the posted date
  fallback rule in the Default view section above. `score`, `scoreReason`
  and `scoreBasis` are `null` until the job is scored. The description is
  left out (it would multiply the response size).

**`GET /api/jobs/:id`**
- One job, same shape plus `description`, `matchedSkills` and
  `missingSkills`, for the row detail panel. 404 if `id` doesn't exist.

**`PATCH /api/jobs/:id`**
- The *only* way `applied` and `will_apply` are ever modified — enforces the
  "scraper never touches these" rule from the schema section.
- Body: `{ "applied"?: boolean, "willApply"?: boolean }` — only these two
  fields are accepted; any other field in the body is rejected (400).
- When `applied` transitions to `true`, the server sets `applied_at = now()`;
  when it transitions back to `false`, `applied_at` is cleared to `null`.
- Returns the updated job row (same shape as above). 404 if `id` doesn't exist.

**`GET /api/companies`**
- Returns every company as `{ "slug", "name", "sectors" }`, sorted by name,
  for the Company and Sector dropdowns.

**`GET /api/cities`**
- Returns every city in any job's `cities`, sorted, with "Remote" last, for
  the City dropdown.

**`GET /api/scrape-status`**
- Returns the most recent `scrape_runs` row per company, so the UI can show
  the error banner described in the Default view section.
- Response: JSON array shaped like:
  ```json
  [
    {
      "company": "RBC",
      "status": "error",
      "errorMessage": "Timed out waiting for job list to render",
      "finishedAt": "2026-09-17T06:03:12-04:00"
    }
  ]
  ```
- Polled by the UI on page load (and optionally on an interval) rather than
  pushed — keeps web and scraper decoupled through Postgres only.

**`GET /api/new-jobs`**
- `{ "count" }`: new jobs from the last scan, whatever their status: per
  company, jobs whose `first_seen_at` is at or after the start of its most
  recent `scrape_runs` row, summed. (`--company` runs count as that
  company's last scan.)

**`GET /api/applied-counts`**
- `{ "last24h", "last7d" }`: jobs with `applied = true` and `applied_at`
  in the past 24 hours / 7 days. Unchecking Applied clears `applied_at`,
  so an unchecked job stops counting.

**`GET /api/scoring-status`**
- `{ "scored", "total", "lastError", "lastErrorAt" }`: how many of the
  default view's jobs have a current score, and the scoring worker's last
  error (null once a later score succeeds). Polled by the UI every minute;
  the table reloads when `scored` changes.

## Scrape schedule

Each configured site is scraped once per day at **6:00 AM** (server-local
time — set the `TZ` env var explicitly on the scraper container so "6am"
doesn't silently mean UTC). Handled by the scraper's own internal scheduler,
not host cron (per the architecture decision above).

## Current scope

- Companies/sources configured so far:
  - **RBC**, Technology/Analytics/Research jobs —
    https://jobs.rbc.com/ca/en/c/technology-analytics-research-jobs
  - **SOTI**, Mississauga HQ / Product Development jobs —
    https://soti.wd3.myworkdayjobs.com/Careers/jobs?locations=023f9d25c4c11000bbfc52f5b4120000&EEB_-_Job_Categories_for_External_Site_Extended=267bdbcbbd671001697698c0843a0001
  - **EA**, Canada / Software Development jobs — https://jobs.ea.com/en_US/careers
  - **BMO**, Canada / Technology jobs — https://jobs.bmo.com/ca/en/search-results
  - **CIBC**, Canada / Information Technology jobs —
    https://cibc.wd3.myworkdayjobs.com/search?jobFamilyGroup=4bbe6c74e8a70126f29430a881012510&Country=a30a87ed25634629aa6c3958aa2b91ea
  - **TD**, Canada / Technology Solutions jobs —
    https://td.wd3.myworkdayjobs.com/en-US/TD_Bank_Careers?jobFamilyGroup=de769652963501f2001247b507040dac&locationCountry=a30a87ed25634629aa6c3958aa2b91ea
  - **Scotiabank**, IT & Digital Banking Jobs (no separate country filter) —
    https://jobs.scotiabank.com/go/IT-&-Digital-Banking-Jobs/2298017/
  - **Manulife**, Canada / Information Technology jobs — scraped from their
    Workday tenant (`manulife.wd3.myworkdayjobs.com/MFCJH_Jobs`) rather than
    the requested careers.manulife.com page, which is WAF-blocked; see
    "Manulife scraping approach" below.
  - **Liberty Mutual**, Canada / Technology jobs — investigated, platform
    confirmed (Eightfold), but currently has **zero** Canada postings; see
    "Liberty Mutual scraping approach" below.
  - **Blizzard**, Canada / Engineering & Technology jobs — investigated,
    platform confirmed, but currently has **zero** Canada postings; see
    "Blizzard scraping approach" below.
  - **Riot Games**, Canada / Engineering jobs — investigated, platform
    confirmed (Greenhouse), but currently has **zero** Canada postings; see
    "Riot Games scraping approach" below.
  - **Nvidia**, Canada / Engineering jobs (Eightfold front-end over
    Workday) — https://jobs.nvidia.com/careers — see "Workday's Cloudflare
    block" below.
  - **UBC**, Canada (Vancouver/Okanagan campuses) / M&P Information Systems &
    Tech jobs (Workday `jobFamily`) —
    https://ubc.wd10.myworkdayjobs.com/ubcstaffjobs — see "UBC scraping
    approach" below.
  - **Reddit**, Canada / Engineering department jobs (Greenhouse) —
    https://job-boards.greenhouse.io/reddit — see "Reddit scraping approach"
    below.
  - **ATS Corporation** (atsautomation.com), Canada / Engineering jobs —
    scraped from its SuccessFactors Jobs2Web site `jobs.atsautomation.com`
    (unblocked 2026-09-25); see "ATS Corporation and Eclipse Automation,
    unblocked" below. (The original 2026-09-19 notes further down describe
    the dead end that came before.)
  - **Intel**, Canada / Software Engineering jobs (Workday `jobFamilyGroup`)
    — https://intel.wd1.myworkdayjobs.com/External — see "Intel scraping
    approach" below.
  - **Oracle**, Canada / Product and Research jobs (Oracle Recruiting Cloud)
    — https://careers.oracle.com/en/sites/jobsearch — see "Oracle scraping
    approach" below.
  - **Spotify**, Canada / Engineering jobs (Lever) —
    https://jobs.lever.co/spotify — see "Spotify scraping approach" below.
  - **Adobe**, Canada / Engineering and Product jobs (Workday apply backend
    via Phenom front-end) — https://careers.adobe.com/us/en/search-results —
    see "Adobe scraping approach" below.
  - **Sony**, Canada / Product Development – Software jobs (Workday, via
    sonyjobs.com's embedded Workday iframe) —
    https://sonyglobal.wd1.myworkdayjobs.com/SonyGlobalCareers — see "Sony
    scraping approach" below.
  - **AMD**, Canada / Engineering jobs (iCIMS via Jibe) — unblocked
    2026-10-02 through careers.amd.com's own Jibe API; see "Sixth wave
    scraping approach" below (the original blocked investigation is under
    "AMD scraping approach").
  - **Uber**, Canada / engineering teams (custom in-house, needs a
    browser) — unblocked 2026-10-02 after Uber moved to jobs.uber.com; see
    "Sixth wave scraping approach" below.
  - **Airbnb**, Canada / Software Engineering jobs (Greenhouse) —
    https://boards-api.greenhouse.io/v1/boards/airbnb — see "Airbnb, Databricks,
    Stripe scraping approach" below. Currently 0 jobs match Canada +
    Software Engineering simultaneously.
  - **Databricks**, Canada / Engineering jobs (Greenhouse) —
    https://boards-api.greenhouse.io/v1/boards/databricks — see "Airbnb,
    Databricks, Stripe scraping approach" below.
  - **Stripe**, Canada / Engineering jobs (Greenhouse, heuristic dept match)
    — https://boards-api.greenhouse.io/v1/boards/stripe — see "Airbnb,
    Databricks, Stripe scraping approach" below.
  - **SAP**, Canada / Software-Design and Development jobs (SAP
    SuccessFactors XML feed + SmartRecruiters; jobs.sap.com was rebuilt
    2026-10-02) — see "SAP scraping approach" below.
  - **Snowflake**, Canada / Engineering jobs (Phenom front-end, Ashby is the
    real ATS) — https://careers.snowflake.com/us/en/search-results?category=Engineering
    — see "Snowflake scraping approach" below.
  - **Metrolinx**, Canada (all jobs are Canada already) / IT-adjacent roles
    (Oracle Fusion Cloud Recruiting) —
    https://www.metrolinx.com/en/about-us/careers — see "Metrolinx scraping
    approach" below.
  - **Eclipse Automation**, Canada / software & engineering roles
    (Dayforce) — unblocked 2026-09-25 once Dayforce's maintenance ended;
    see "ATS Corporation and Eclipse Automation, unblocked" below.
  - **Meta**, Canada / Software Engineering jobs — built
    (`scrapers/meta.py`); it runs a full Playwright browser session on
    every scrape run because its GraphQL API requires per-session
    anti-automation tokens. See "Meta scraping approach" below.
  - **Amazon**, Canada / Software Development jobs (custom in-house JSON
    API) — https://www.amazon.jobs/en/search.json — see "Amazon scraping
    approach" below.
  - **Google**, Canada / Software Engineer jobs (custom in-house,
    server-rendered, free-text relevance search) —
    https://www.google.com/about/careers/applications/jobs/results — see
    "Google scraping approach" below.
  - **Apple**, Canada / Software and Services team jobs (custom in-house) —
    https://jobs.apple.com/en-us/search?location=canada-CANC — see "Apple
    scraping approach" below.
  - **Microsoft**, Canada / Software Engineering department jobs
    (Eightfold) — https://apply.careers.microsoft.com — see "Microsoft
    scraping approach" below.
  - **IBM**, Canada / Software Engineering jobs (IBM's own Elasticsearch
    search index; Avature is the underlying application system) —
    https://www.ibm.com/careers/search — see "IBM scraping approach" below.
  - **Canonical**, Canada-adjacent / Engineering jobs (Greenhouse; see
    caveats on Canada and category matching below) —
    https://boards-api.greenhouse.io/v1/boards/canonical — see "Canonical
    scraping approach" below.
  - **Shopify**, Canada/Americas-remote / Engineering jobs (Ashby data via
    the careers page's React Router loader) — https://www.shopify.com/careers
    — see "Shopify, Thomson Reuters, Salesforce, Autodesk, Sun Life scraping
    approach" below.
  - **Thomson Reuters**, Canada / Technology Careers jobs (Workday) —
    https://thomsonreuters.wd5.myworkdayjobs.com/External_Career_Site
  - **Salesforce**, Canada / Software Engineering jobs (Workday) —
    https://salesforce.wd12.myworkdayjobs.com/External_Career_Site
  - **Sun Life**, Canada / IT jobs (Workday) —
    https://sunlife.wd3.myworkdayjobs.com/Experienced-Jobs
  - **Autodesk**, Canada / Development Engineering + Technology jobs
    (Eightfold) — https://jobs.autodesk.com/careers — see "Autodesk" under
    "ATS Corporation and Eclipse Automation, unblocked" below.
  - Fourth wave, batches 2–6 (all Canada-scoped, tech/engineering
    categories; see "Fourth wave, batches 2–6 scraping approach" below for
    per-company details): **Cohere** (Ashby), **Wealthsimple** (Ashby),
    **Faire** (Greenhouse), **Cloudflare** (Greenhouse), **Dropbox**
    (Greenhouse), **Pinterest** (Greenhouse), **Instacart** (Greenhouse),
    **Coinbase** (Greenhouse), **National Bank** (Avature), **Intact**
    (Paradox since 2026-12-17), **Canada Life** (SuccessFactors Jobs2Web), **Questrade**
    (Dayforce), **Interac** (Workday), **Rogers** (SuccessFactors
    Jobs2Web), **Bell** (Phenom → SuccessFactors), **TELUS**
    (SuccessFactors Jobs2Web — currently zero tech postings), **Ubisoft**
    (SmartRecruiters), **Clio** (Workday), **1Password** (Ashby),
    **Kinaxis** (iCIMS via Jibe), **OpenText** (Phenom → SuccessFactors),
    **Geotab** (Greenhouse), **D2L** (Greenhouse), **Arctic Wolf**
    (Workday), **Workday** (Workday).
  - Fifth wave (all Canada-scoped, tech/engineering categories; see "Fifth
    wave scraping approach" below):
    - Greenhouse: **Ada**, **League**, **Tenstorrent**, **DoorDash**,
      **Lyft**, **Okta**, **Asana**, **Samsara**, **Twilio**, **Affirm**,
      **Figma**, **Datadog**.
    - Ashby: **Jobber**, **Neo Financial**, **KOHO**, **Benevity**,
      **Hopper**, **Loopio**, **Thinkific**.
    - Lever: **Waabi**, **EQ Bank**.
    - Workday (**Cisco**, **Mastercard**, **OMERS** and **PayPal** are read
      from their own career sites since 2026-12-17; see "Workday's
      Cloudflare block" below): **Ciena**, **CPP
      Investments**, **Ontario Teachers'**, **Desjardins**,
      **Loblaw Digital**, **Canadian Tire**, **CAE**, **ApplyBoard**,
      **BlackBerry** (+ QNX), **Cadence**.
    - Eightfold: **Qualcomm**, **Ericsson**, **ATB Financial**.
    - Oracle Recruiting Cloud: **Nokia**, **Definity**, **Fortinet**.
    - Phenom → Taleo: **Air Canada**.
    - SuccessFactors Jobs2Web: **Celestica**, **Hydro One**, **City of
      Toronto**, **Bank of Canada**.
    - SmartRecruiters: **Arista Networks**.
    - TalentBrew → Avature: **Intuit**, **Synopsys**.
    - Other: **Xanadu** (HiBob), **Vidyard** (Kula), **FreshBooks** (Gem).
  - Sixth wave (all Canada-scoped, tech roles; see "Sixth wave scraping
    approach" below):
    - Greenhouse: **StackAdapt**, **Anthropic** (also covers Claude),
      **PlayStation** / Sony Interactive Entertainment, **Hudson River
      Trading**, **Jane Street**.
    - Ashby: **OpenAI** (also covers ChatGPT).
    - SmartRecruiters: **CD PROJEKT RED**.
    - Workday: **General Motors**, **BCAA**, and **Accenture** (read from
      accenture.com since 2026-12-17).
    - Oracle Recruiting Cloud: **American Express**.
    - Eightfold (older apply/v2 API): **Netflix**.
    - SuccessFactors: **EY** (Jobs2Web), **Deloitte** (Canada, newer
      client-rendered career site).
    - iCIMS via Jibe: **AMD**.
    - GC Jobs: **Government of Canada**, **Statistics Canada**, **National
      Research Council Canada**.
    - Other: **Government of British Columbia** (hrsmart), **TransLink**
      (PeopleSoft), **BC Centre for Ability** (ADP Workforce Now), **Uber**
      (custom, Playwright), **Optiver**, **Two Sigma** (Avature), **KPMG
      US**, **Dev Information Technology**, **NASA** (USAJOBS), **Y
      Combinator**.
    - Covered by an existing scraper, no module of their own: **Slack**
      (cross-posted to Salesforce's Workday site, so it shows up under
      Salesforce), **RBC Borealis**, **RBC Capital Markets / Wealth
      Management / Global Asset Management** (all on jobs.rbc.com), **TD
      Securities**, **BMO Capital Markets**, **Scotiabank Global Banking and
      Markets**, **EA SPORTS** (all on their parent's career site).
  - **Symcor**, Canada / technology departments (Dayforce), and **Tata
    Consultancy Services**, Canada / Technology function (TCS's own iBegin
    portal) — see "Symcor and TCS" below.
  - Seventh wave (companies with data roles in Toronto/Vancouver; see
    "Seventh wave and widening" below):
    - Workday (**Citi** and **Allstate** are read from their own career
      sites since 2026-12-17): **Capital One**, **Equifax**, **TransUnion**,
      **Morningstar**, **Aviva**, **Moneris**,
      **Brookfield**, **Rakuten Kobo**, **Fidelity Canada**, **Ontario
      Health**, **Samsung** (plus Samsung Research America's Greenhouse
      board).
    - Greenhouse: **Block**, **Later**, **AbCellera**, **Hootsuite**, **LG
      AI Research**.
    - Ashby: **Float**, **Visier**. Lever: **Wattpad**.
    - SmartRecruiters: **NielsenIQ**, **University Health Network**.
    - Jobs2Web: **ICBC**, **University of Toronto**.
    - Other: **lululemon** (Avature keyword search), **D-Wave** (Rippling),
      **ICES** (BambooHR).
    - Added 2026-11-11: **Mars** (Phenom front-end over Workday).
  - Added 2026-11-22 (see "Siemens, JPMorgan Chase and KPMG" below):
    **Siemens**, Canada (Avature); **JPMorgan Chase**, **Canada + US**,
    no senior titles (Oracle Recruiting Cloud); **KPMG**, Canada (iCIMS
    via Jibe).
  - **Loblaw** (was "Loblaw Digital") now reads careers.loblaw.ca, a
    Paradox site, since its Workday sites went empty.
  - Investigated but **not scraper-ready**: **CGI**, **Ontario Public
    Service**, **Tesla**, **CN** (see "Fifth wave scraping
    approach" below), **Citadel** (see "Sixth wave scraping approach"),
    and LinkedIn, Dialpad, Super.com, Dapper Labs, Huawei Canada, Nielsen,
    SickKids, BC Hydro, Vancity, TMU, SFU and the OSC (see "Seventh wave
    and widening").
- More companies and filters will be added later; scraper architecture should
  make adding a new company a matter of adding a new scraper module + a
  `companies` row (with its `sectors`, or it shows up under "Other"), not
  restructuring shared code.

### RBC scraping approach (investigated 2026-09-17)

RBC's careers site runs on Phenom People's Career Site Builder — looks
JS-heavy, but the job data for each page of results is actually embedded
directly in the server-rendered HTML, so **no browser/Playwright is needed
for RBC**: a plain HTTP GET (`httpx`) is enough. Confirmed with plain `curl`
(no special headers, cookies, or session) — no bot-blocking encountered.

- Each category/search page embeds a `<script>var phApp = phApp || {...}`
  blob containing a JSON object; the job listings live in there. Extract by
  locating that blob and parsing it as JSON (don't regex the fields
  individually — the blob is one JSON object, so parse it once).
- **Pagination**: append `?from=<offset>&s=1` to the URL, `offset` in steps
  of 10 (10 jobs embedded per page) — e.g. `...jobs?from=10&s=1` for the
  second page. Keep incrementing until a page returns no new job IDs.
  Query params like `start=` (a natural first guess) are silently ignored —
  `from` is the real one, found by watching the network request an actual
  "Next" click fires in a real browser.
  - The default sort ("most relevant") isn't fully stable across requests —
    consecutive pages can overlap slightly. Doesn't matter functionally
    (the upsert on `(company_id, external_id)` makes re-seeing a job a
    no-op), but prefer a "most recent" sort param if/when reused for other
    categories, to minimize redundant fetches.
- **Fields available per job** (confirmed from the embedded blob):
  `jobId` (e.g. `"R-0000170843"` — use as `external_id`), `title`,
  `postedDate` (ISO datetime, e.g. `"2026-08-12T00:00:00.000+0000"` — take
  the date part), `category`, `location` / `cityStateCountry`, and
  `applyUrl` — the real application link, which points at
  `*.wd3.myworkdayjobs.com` for every job seen. **`platform` = `"Workday"`**
  for RBC (answers the open question below).

### SOTI scraping approach (investigated 2026-09-18)

SOTI's careers site runs on Workday directly (`*.wd3.myworkdayjobs.com`) —
unlike RBC's Phenom People site, so this isn't the same scraping approach,
just the same downstream ATS. Workday exposes an undocumented but stable
JSON API (`/wday/cxs/...`, "CXS" = Workday's candidate experience API) — no
Playwright needed, plain HTTP calls with `httpx` are enough.

- **List endpoint**: `POST https://soti.wd3.myworkdayjobs.com/wday/cxs/soti/Careers/jobs`
  with a JSON body `{"appliedFacets": {...}, "limit": N, "offset": N, "searchText": ""}`.
  `appliedFacets` keys are Workday facet parameter names (e.g. `locations`,
  `EEB_-_Job_Categories_for_External_Site_Extended`); values are lists of
  opaque facet IDs — the same IDs that appear as query params on the site's
  own filtered URL (confirmed the two IDs in this scrape's URL resolve to
  "Mississauga, Canada – Meadowvale Office (HQ)" and "Product Development"
  respectively, via the facet metadata returned by the same endpoint called
  with an empty `appliedFacets`).
- **Pagination**: `limit`/`offset` in the request body, in contrast to RBC's
  query-string pagination. Increment `offset` by `limit` until it reaches
  the response's `total`.
- **Fields available per job** from the list response: `title`,
  `externalPath` (relative job URL), `locationsText`, `bulletFields[0]` (the
  job requisition ID, e.g. `"R09972"` — use as `external_id`), and
  `postedOn` — a relative string ("Posted 18 Days Ago"), **not** a usable
  date.
- **No per-job category or exact date** in the list response — unlike RBC's
  embedded blob. Since this scraper's `appliedFacets` are fixed to one
  category, `category` is hardcoded to that facet's label rather than read
  per job.
- **Exact posted date + canonical apply URL**: fetch each job's detail page,
  `GET https://soti.wd3.myworkdayjobs.com/wday/cxs/soti/Careers<externalPath>`.
  Its `jobPostingInfo.startDate` is a plain ISO date (e.g. `"2026-08-31"`) —
  confirmed this lines up exactly with the list's relative "Posted N Days
  Ago" text (N days before the date this was checked). `jobPostingInfo.externalUrl`
  is the canonical apply URL (same domain, no separate ATS redirect — unlike
  RBC, SOTI's own careers site *is* the Workday instance). `jobReqId` there
  matches `bulletFields[0]` from the list response. **`platform` =
  `"Workday"`** for SOTI.
- This means one extra HTTP request per job per run (~12 jobs currently for
  this filter combination) — acceptable at this volume and cadence
  (once/day).

### EA scraping approach (investigated 2026-09-18)

EA's careers site (`jobs.ea.com`) runs on Avature, a third ATS distinct from
both RBC's (Phenom) and SOTI's (Workday). Unlike either of those, job data
isn't embedded as one parseable JSON blob — this is a plain server-rendered
HTML listing, so it's parsed with BeautifulSoup (`bs4`, added to
`requirements.txt`) instead.

- The filter form's "Country" and "Job Category" fields are Avature
  "dataset" fields backed by an autocomplete API — their option values are
  opaque numeric IDs not present anywhere in the static HTML (they're
  fetched as you type). Found these by driving the real filter UI with
  Playwright (installed temporarily for this investigation, not added to
  `requirements.txt` since the scraper itself doesn't need a browser) and
  capturing the request the filter form fires on submit:
  `8171=10577` is Country=Canada, `4536=8301` is Job Category=Software
  Development.
- The resulting listing URL is a plain GET, no session/cookies required:
  `https://jobs.ea.com/en_US/careers/Home/?8171=[10577]&8171_format=5683&4536=[8301]&4536_format=3019&listFilterMode=1`.
  The `_format` values are fixed companions to each field, not independently
  meaningful. **Pagination**: `jobOffset`, in steps of 20 — the site
  hard-caps the actual page size at 20 regardless of what `jobRecordsPerPage`
  requests (tried up to 200, still got 20 back).
- **Fields available per job** from the listing: title + detail URL
  (`.article__header__text__title a`), primary location
  (`.list-item-location`), and a numeric role ID that appears both as the
  URL's trailing path segment and as `.list-item-id` ("Role ID <n>") — used
  as `external_id`.
- **No per-job category or posted date** anywhere in the listing or detail
  page (checked both). Since this scraper's query is fixed to one category,
  `category` is hardcoded to that facet's label, same reasoning as SOTI.
- **Posted date**: EA also publishes an RSS feed at the same path
  (`Home/feed/`) that accepts the identical filter params and includes a
  real `pubDate` per job — but confirmed it always returns only its 20
  *most-recently-posted* matches for the given filter, completely ignoring
  `jobRecordsPerPage`/`jobOffset` (tried several values, got the same 20
  items back every time, in a different order/set than the default listing
  sort). So it's a partial, best-effort source: the scraper builds an
  `external_id -> pubDate` lookup from it once per run, and jobs outside
  that newest-20 slice just get `posted_date = None` — which is the
  sanctioned behavior per the posted-date-fallback rule (UI falls back to
  `first_seen_at`), not a workaround.
- **`platform` = `"Avature"`** for EA.

### BMO, CIBC, TD, Scotiabank scraping approach (investigated 2026-09-18)

Added four more companies in one pass, each landing on a platform already
covered by an existing scraper except Scotiabank:

- **BMO** (`scrapers/bmo.py`) — Phenom People, same as RBC (`phApp.ddo`
  blob). Two differences from RBC's scraper:
  - BMO's `/ca/en/` site section is Canada-only already (its own `country`
    facet reports 100% "Canada"), so "Country: Canada" needs no explicit
    filter.
  - Category filtering is a plain human-readable query param,
    `?category=Technology` (matches the facet label exactly, confirmed by
    the totalHits dropping to that facet's own count) — no opaque ID, unlike
    Workday. **Pagination quirk**: combining RBC's `&s=1` param with
    `category=...` here silently drops the category filter back to the
    unfiltered full set. Omitting `s` and paginating with `from=N` alone
    works correctly with the filter applied — confirmed via distinct,
    correctly-categorized jobs on later pages. `platform = "Workday"`,
    same as RBC (BMO's `applyUrl` also points at `*.wd3.myworkdayjobs.com`).
- **CIBC** (`scrapers/cibc.py`) and **TD** (`scrapers/td.py`) — Workday, same
  approach as SOTI. Facet parameter names differ per tenant (CIBC:
  `jobFamilyGroup` + `Country`; TD: `jobFamilyGroup` + `locationCountry`,
  the latter nested under a `locationMainGroup` facet group) but were
  confirmed against each site's own facet metadata, same as SOTI's. Notably,
  the Canada country-facet ID (`a30a87ed25634629aa6c3958aa2b91ea`) is
  identical across SOTI, CIBC, and TD — Workday appears to reuse common
  reference IDs (at least for countries) across independent tenants, though
  each tenant still needs its own facet *parameter name* confirmed
  separately.
  - TD's `bulletFields` includes a second element beyond the requisition ID
    — its "Job Family" (a finer sub-category under "Job Category", e.g.
    "Engineering", confirmed against TD's own `jobFamily` facet values). Used
    directly as `category` instead of hardcoding "Technology Solutions",
    since it's real per-job data. CIBC has no such second field, so its
    scraper hardcodes "Information Technology" like SOTI does.
  - **Bug found and fixed while building these**: the original SOTI/CIBC/TD
    scrapers re-read `total` from every page's response to decide when to
    stop paginating. TD's API reports `total: 0` on every page after the
    first (confirmed directly), which made `offset >= total` trip
    immediately and silently truncated results to just the first two pages
    (40 of TD's 95 matching jobs). Fixed in all three Workday scrapers to
    only trust `total` from the first page's response.
- **Scotiabank** (`scrapers/scotiabank.py`) — a fourth ATS platform: SAP
  SuccessFactors (Jobs2Web career site layer). Plain server-rendered HTML
  table, no session/JS needed, parsed with BeautifulSoup.
  - The given URL (`/go/IT-&-Digital-Banking-Jobs/2298017/`) is itself the
    category-specific landing page (Scotiabank's own "Technology" filter,
    per the request) — not a generic search with query-string facets. Only
    "Technology" was requested for Scotiabank, with no separate country
    filter (unlike BMO/CIBC/TD), so the scraper takes this page as-is,
    whatever countries happen to be in it.
  - **Pagination** is a URL *path segment*, not a query param, in steps of
    the page size (25): `.../2298017/0/`, `.../2298017/25/`, etc. — `/0/` is
    confirmed equivalent to the bare category URL (both report "Page 1"),
    so the scraper always includes the offset segment uniformly.
  - No per-job category is shown (the whole page is one category already),
    so `category` is hardcoded to the page's own label ("IT & Digital
    Banking Jobs"), same reasoning as the Workday scrapers.
  - Posted date is a plain human-readable string per row (e.g. "Sep 18,
    2026"), parsed directly — no RSS-style partial-coverage workaround
    needed here, unlike EA.
  - **`platform` = `"SuccessFactors"`** for Scotiabank.

### Manulife scraping approach (investigated 2026-09-19)

**careers.manulife.com is unscrapeable — don't retry it without new
information.** It's a Phenom People front-end (same `/{locale}/c/<category>-jobs`
URL shape as RBC), but Akamai returns an immediate 403 "Access Denied" block
page to every automated client tried: plain HTTP, full browser-like headers,
and a real headless Chromium — from three different networks, including the
personal server this scraper actually runs from. Every path on the domain is
blocked, including the site root and `manulife.com` itself. It's a flat WAF
block, not a JS challenge, so there's no challenge for a scraper to solve and
no amount of header/browser tuning helps.

Instead, `scrapers/manulife.py` scrapes **Manulife's Workday tenant
directly** — Workday is the system of record behind that Phenom front-end
(as it is for RBC and BMO, whose apply links also point at Workday), and its
API isn't behind the WAF.

- Tenant/site: `manulife.wd3.myworkdayjobs.com/MFCJH_Jobs` — a combined
  Manulife/John Hancock careers site. The site ID is not guessable (a dozen
  plausible names all 404'd); it was found from a real apply link to this
  tenant published on a third-party job aggregator.
- Facet parameters are `jobFamilyGroup` and `Location_Country`, confirmed
  against the tenant's own facet metadata: `838ae04677e543c2a0a85dfd1cab030a`
  = "Information Technology Group" (33 Canadian jobs), and the usual shared
  `a30a87ed25634629aa6c3958aa2b91ea` = "Canada".
- **Caveat on the category mapping**: because the Phenom site is unreachable,
  there's no way to verify that its "technology-jobs" category contains
  exactly the same jobs as Workday's "Information Technology Group". It's the
  obvious direct match, but adjacent Workday groups exist that a "technology"
  bucket *might* also include — most plausibly "Advanced Analytics - AI
  Group" (10 Canadian jobs). Adding it would be a one-line change to
  `CATEGORY_FACET_ID`'s list in the scraper if that's ever wanted.
- `bulletFields` is `[reqId, city]` here (the second element is a location,
  not a category like TD's), so `category` is hardcoded to the facet label.
- **Location comes from the detail endpoint**, unlike the other Workday
  scrapers: Manulife has many multi-location postings whose listing
  `locationsText` is just a placeholder like "2 Locations" / "50 Locations",
  while the detail endpoint's `location` is always a real place name.

### Liberty Mutual, Blizzard, Riot Games, Nvidia, UBC, Reddit, ATS Corporation scraping approach (investigated 2026-09-19)

Batch investigation for a second wave of companies. Three of these
(Liberty Mutual, Blizzard, Riot Games) have their platform/API fully
confirmed but currently have **zero** Canada job postings — not a scraping
failure, confirmed by testing the filter against a known-populated value
(Liberty Mutual) or the full unfiltered facet aggregation (Blizzard, Riot).
Scraper modules for these should still be written per CLAUDE.md's shared
interface, they'll just return an empty list most of the time until Canada
roles open up.

- **Liberty Mutual** — real URL `https://searchjobs.libertymutualgroup.com/careers`.
  Platform: **Eightfold** (confirmed via `X-EF-NS`/`X-EF-CID` response headers,
  `/gen/js/ef-*.js` assets). Public JSON API:
  `GET https://searchjobs.libertymutualgroup.com/api/apply/v2/jobs?domain=libertymutual.com&start=0&num=<N>&query=`
  — note `domain` must be `libertymutual.com`, not `libertymutualgroup.com`
  (the latter silently returns a generic 404-shell). Pagination: `start`/`num`
  query params. Filtering: `location=` and `department=` query params are
  real and confirmed working (`location=Boston, Massachusetts, United States`
  → 120 results; `location=Canada` → 0; `department=Technology&location=Canada`
  → 0). Fields per job (`positions[]`): `display_job_id` (e.g.
  `"2026-261897"`, matches the site's visible req-ID format — use as
  `external_id`), `name`, `location`/`locations[]`, `department`,
  `canonicalPositionUrl`, `t_create` (real Unix timestamp, genuine posted
  date, not relative text). `platform` = **`"Eightfold"`**.
- **Blizzard** — real URL `https://careers.blizzard.com/global/en`, still a
  standalone site (not folded into Microsoft's careers portal). Platform:
  **Phenom People** front-end (same `phApp.ddo` blob pattern as RBC/BMO), but
  every job's `applyUrl` points at
  `xboxgaming.wd1.myworkdayjobs.com/Blizzard_External_Careers/...` — i.e. the
  real ATS behind it is Microsoft's Xbox Gaming Workday tenant, post-acquisition
  (same reasoning as Manulife: record the real backend, not the Phenom shell).
  Category page: `https://careers.blizzard.com/global/en/engineering-technology`
  → search results via `rk=l-engineering-technology` (confirmed real category
  refinement param; the facet in the returned blob showed `{"Engineering":9}`
  exclusively when applied). Pagination: `from=N` in steps of 10, same
  "most-relevant sort isn't fully stable" caveat as RBC. **No server-side
  Canada filter could be confirmed** — the `country` facet across all 47 open
  roles sitewide is US/China/Ireland only right now, so there's no live
  Canadian job to reverse-engineer a filter param from. Given the low volume
  (9 jobs in this category), the scraper should fetch the category's full
  unfiltered result set and filter `country === "Canada"` client-side in
  Python, rather than relying on an unconfirmed facet param. Fields: same
  blob shape as RBC (`jobId`, `title`, `postedDate`, `category`,
  `location`/`cityStateCountry`, `country`, `applyUrl`). `platform` =
  **`"Workday"`** (per the applyUrl convention established for RBC/BMO).
- **Riot Games** — real URL `https://www.riotgames.com/en/work-with-us`, a
  genuinely custom-built React site, but job detail pages embed the standard
  Greenhouse widget (`<div id="grnhse_app">`, board token `riotgames`), so
  the canonical data source is Greenhouse's public API:
  `GET https://boards-api.greenhouse.io/v1/boards/riotgames/jobs?content=true`
  (155 jobs, one call, no pagination needed). Greenhouse's public boards API
  has **no server-side location filter** (`location=` query param is
  ignored — confirmed by diffing filtered vs. unfiltered responses); Canada
  jobs must be found by client-side filtering `location.name`. Currently **0**
  Canada jobs (matches the site's own location dropdown, which has no
  Canada option right now). Category facet: each job's `metadata[]` array
  has a `"Craft"` field with confirmed values including `"Software
  Engineering Group"`, `"Engineering"`, `"Infrastructure"`, `"QA Group"`,
  `"Data"`. Fields: `id` (stable numeric, use as `external_id`),
  `requisition_id` (e.g. `"REQ-0010050"`), `title`, `absolute_url`,
  `location.name`, `departments[]`, `offices[]`, `metadata[]`,
  `first_published` (real ISO datetime, distinct from `updated_at`).
  `platform` = **`"Greenhouse"`**.
- **Nvidia** — tenant `nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite`,
  Workday CXS API at `.../wday/cxs/nvidia/NVIDIAExternalCareerSite/jobs`.
  Category facet `jobFamilyGroup`, Engineering =
  `0c40f6bd1d8f10ae43ffaefd46dc7e78`. Country is **not** a flat facet like
  other tenants — nested under `locationHierarchy1` (under a
  `locationMainGroup`), Canada = `2fcb99c455831013ea529c3b93ba3236` — a
  tenant-specific ID, *not* the shared `a30a87ed25634629aa6c3958aa2b91ea` used
  by SOTI/CIBC/TD/Manulife, reconfirming that every tenant's facet IDs need
  independent verification. Combined query
  (`appliedFacets: {"jobFamilyGroup":[...], "locationHierarchy1":[...]}`)
  confirmed working: **10 real Canada + Engineering jobs**. Pagination:
  `limit`/`offset` in the POST body; trust `total` only from the first page
  (per the existing TD bug fix). `bulletFields` is single-element here
  (`[reqId]`, no second field like TD/Manulife). Detail endpoint confirmed
  at `.../wday/cxs/nvidia/NVIDIAExternalCareerSite<externalPath>` for real
  `startDate`/`location`/`externalUrl`. `platform` = **`"Workday"`**.
- **UBC** — three separate Workday sites by employee type; staff jobs are
  the relevant one: `ubc.wd10.myworkdayjobs.com/ubcstaffjobs`, CXS API at
  `.../wday/cxs/ubc/ubcstaffjobs/jobs`. No country filter needed — every
  location facet value is already a BC campus. Category facet is
  `jobFamily`, fine-grained by union/role rather than a broad tech bucket;
  closest Software-Engineering equivalent, confirmed against actual returned
  job titles ("Programmer Systems Analyst II", "Support Analyst I", "Network
  Analyst I, Wireless"): **`"M&P Information Systems & Tech"` =
  `0f50d6e300ee011d7120b51e4001a9f9`** (4 jobs). Detail endpoint confirmed at
  `.../wday/cxs/ubc/ubcstaffjobs/job/<externalPath>`. `platform` =
  **`"Workday"`**.
- **Reddit** — real URL `https://job-boards.greenhouse.io/reddit`. Platform:
  Greenhouse (Greenhouse's own hosted board domain, unambiguous). API:
  `GET https://boards-api.greenhouse.io/v1/boards/reddit/jobs?content=true`
  (156 jobs, one call). Same as Riot: **no server-side location filter**
  (confirmed by diffing `?location=Canada` against the unfiltered response —
  identical); client-side filtering on `location.name` found **13 real
  Canada jobs** (Toronto, Remote-Ontario, Remote-BC), skewing
  Ads/Data-Science-adjacent rather than pure "Software Engineering." A
  richer endpoint, `GET https://boards-api.greenhouse.io/v1/boards/reddit/departments`,
  returns Greenhouse's actual department tree with parent/child IDs —
  top-level **`"Engineering"` department, id `16253`** (children include
  `"Ads Engineering"`, `"Machine Learning"`, `"BE Platform"`, `"Site
  Reliability"`, `"FE Platform"`) — a more precise category scope than
  string-matching, using each job's `departments[]` array (note: the
  `metadata[]` entry literally named `"Department"` was `null` on the job
  inspected — `departments[]` at the top level is the reliable field, not
  that metadata entry). `platform` = **`"Greenhouse"`**.
- **ATS Corporation** (real domain is `atsautomation.com` —
  `atscorporation.com` is an unrelated parked/for-sale domain, confirmed via
  its Akamai "forsale.godaddy.com" block page; don't confuse the two).
  Careers site `https://jobs.atsautomation.com/` redirects into
  `career5.successfactors.eu/career?...&company=atsP2` — **SAP
  SuccessFactors classic Recruiting Career Site** (RCM), a different layer
  than Scotiabank's Jobs2Web — confirmed via `/ui/rcmcareer/`,
  `/ui/rcmjobsearch/`, `/ui/ravcareer/` asset paths. **Investigation
  incomplete**: unlike Scotiabank's plain server-rendered HTML, this career
  site's search is a session/CSRF-token-driven AJAX widget (SF's internal
  "ASProxy" RPC protocol) — not callable blind with curl/httpx. The standard
  SF OData endpoint (`career5.successfactors.eu/odata/v2/JobRequisitionLocale?company=atsP2`)
  returned a bare 404, so that path is out. This needs the same treatment as
  EA's original investigation: drive the real search form once with
  Playwright, capture the exact POST it fires (URL, body shape, and
  whatever session/CSRF token it needs), then decide whether that request
  can be replayed headlessly. Not scraper-ready yet. `platform` will be
  **`"SuccessFactors"`** once confirmed.

### Intel, Oracle, Spotify, Adobe, Sony, AMD, Uber scraping approach (investigated 2026-09-19)

- **Intel** — the marketing-facing `jobs.intel.com` domain is currently dead
  (every path 301s to a broken-link redirector); the real backend is
  Workday, tenant `intel.wd1.myworkdayjobs.com/External`, CXS API confirmed
  (`total: 615` globally). Category facet `jobFamilyGroup`, "Software
  Engineering" = `ace7a3d23b7e01a0544279031a0ec85c`. **No country-level
  facet** — locations are city-granular under `locationMainGroup` →
  `locations`; Canada requires passing **both** `"Canada, Toronto"`
  (`1e4a4eb3adf1019f4237e975bf81b3ce`) and `"Virtual Canada"`
  (`3d7e019f2bb20100b6accdbea05c0000`) — confirmed Toronto-only gives 0,
  both together gives 3 (all "Virtual Canada"). Pagination: `limit`/`offset`
  body fields, standard CXS. `bulletFields` is single-element (`[reqId]`).
  `platform` = **`"Workday"`**.
- **Oracle** — its own product, **Oracle Recruiting Cloud** (Fusion Cloud
  HCM), not a third-party ATS. Public, unauthenticated REST API found via
  the CSP header on `oracle.com/careers/`:
  `GET https://eeho.fa.us2.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList&finder=findReqs;siteNumber=CX_1,facetsList=LOCATIONS;CATEGORIES,limit=20,offset=0`
  (confirmed 200, `TotalJobsCount: 2261`). Category filter:
  `selectedCategoriesFacet=<id>` from the response's own `categoriesFacet`
  array (e.g. "Product and Research" = `302958497961752`). **Canada filter
  is fuzzy, not exact** — both `location=Canada` and
  `selectedLocationsFacet=300000000106749` return the same 8-job set, but
  some have `PrimaryLocation: "United States"` (confirmed by inspection, not
  a bug on our end) — the scraper must fetch that candidate set and
  client-side-filter on `PrimaryLocation` containing `"Canada"`. Fields:
  `Id`, `Title`, `PostedDate` (already a plain ISO date — no fallback
  needed), `PrimaryLocation`, `JobFamily`/`JobFunction` (null in practice at
  this site number — don't rely on them). Pagination: standard
  `limit`/`offset`. `platform` = **`"Oracle Recruiting Cloud"`**.
- **Spotify** — `lifeatspotify.com`'s own API
  (`api.lifeatspotify.com/wp-json/animal/v1/job/search`) only does
  client-side filtering (ignores query params) and is a thin wrapper; the
  real backend ATS is **Lever**, confirmed via each job's `apply` link
  pointing at `jobs.lever.co/spotify/...`. Scrape Lever directly:
  `GET https://api.lever.co/v0/postings/spotify?mode=json` (no auth, 71
  postings in one call, `skip=N` pagination exists but isn't needed at this
  size). No server-side Canada/category filter; each posting has `country`
  (ISO-2, e.g. `"CA"`) and `categories.department` — filter client-side.
  Currently **0 Canada+Engineering** (the one Canada posting found is
  department "Data and Analytics", not Engineering — a legitimate empty
  result). Fields: `id` (UUID, stable), `text` (title), `categories.*`,
  `country`, `createdAt` (real epoch-ms, clean date), `hostedUrl`.
  `platform` = **`"Lever"`**.
- **Adobe** — Phenom People, same `phApp.ddo` blob family as RBC/BMO
  (`careers.adobe.com/us/en/search-results?category=<label>`), confirmed by
  `totalHits` changing with the category param. **Country query param does
  not work** — every variant tried (`country=Canada/CA/canada`,
  `locations=Canada`, array/bracket forms) returned identical, unfiltered
  `totalHits` still containing non-Canada jobs; there's no separate `/ca/en/`
  locale (redirects back to `/us/en`). Must fetch the category-filtered
  pages and filter **client-side** on each job's `"country"` field (full
  name, e.g. `"United States of America"`) — confirmed exactly **7 Canada
  jobs** company-wide right now. Pagination: `&from=<offset>&s=1`, 10/page,
  same not-fully-stable-sort caveat as RBC. Every job's `applyUrl` points at
  `adobe.wd5.myworkdayjobs.com` — same Phenom-front/Workday-apply
  relationship as RBC/BMO. `platform` = **`"Workday"`**.
- **Sony** — `sony.com`'s own corporate careers page is flat-403-blocked
  (Akamai, same category of block as Manulife, not investigated further).
  The real public careers site is **`sonyjobs.com`**, whose `jobs.html`
  statically embeds `<iframe src="https://sonyglobal.wd1.myworkdayjobs.com/SonyGlobalCareers">`
  — Workday, tenant `sonyglobal`, confirmed via the CXS API (`total: 111`
  globally, spans multiple Sony subsidiaries as `Company` facet values).
  Country facet `locationCountry`, Canada =
  `a30a87ed25634629aa6c3958aa2b91ea` — **the same shared cross-tenant ID**
  already seen on SOTI/CIBC/TD/Manulife. Category facet `jobFamilyGroup`,
  the Software-Engineering-equivalent value is specifically
  `"Product Development_Software"` = `bf0e94cb2dac0126e6d1bfd19e01df13`
  (distinct from a broader parent "Product Development" facet). Combined
  filter confirmed working mechanically; currently **0** jobs in that exact
  combination (Canada-only gives 1 unrelated marketing role — legitimate
  empty result for the SWE slice). Detail endpoint confirmed for real
  `startDate`. `platform` = **`"Workday"`**.
- **AMD** — *(Unblocked 2026-10-02 via careers.amd.com's own Jibe API; see
  "Sixth wave scraping approach". Original notes follow.)* **Blocked, no
  workaround found.** `careers.amd.com` points at
  `careers-amd.icims.com` (iCIMS) as its actual system of record (no
  evidence of a secondary underlying ATS to fall back to, unlike Manulife).
  Every direct request to the iCIMS jobs-search endpoint — with or without
  browser-like headers — returns `405` with `x-amzn-waf-action: captcha`
  (an AWS WAF bot challenge; same category of problem as Manulife's Akamai
  block, different vendor/mechanism). The public careers page itself has no
  server-rendered job data to fall back to either. Not scraper-ready;
  `platform` would be **`"iCIMS"`** if a workaround is ever found. A real
  Playwright pass could confirm whether the WAF challenge is solvable
  non-interactively, but Manulife's experience suggests it may not be worth
  pursuing.
- **Uber** — *(Unblocked 2026-10-02: careers moved to jobs.uber.com; see
  "Sixth wave scraping approach". Original notes follow.)* **Blocked,
  unresolved.** `careers.uber.com` → a custom in-house
  Next.js app, no third-party ATS vendor signature found anywhere in its
  rendered HTML or JS bundles. Its job-search mutation endpoint
  (`POST /api/loadSearchJobsResults`) returns `403 Missing csrf token` — an
  app-level CSRF gate, not a WAF/Cloudflare block (Cloudflare's own cookie
  was present and not the blocker). Real Canada SWE postings do exist
  (confirmed via web search of individual `.../careers/list/<id>/` pages,
  e.g. "Software Engineer II (Backend), Airports - Toronto, Canada") but
  couldn't be enumerated without a real browser session to acquire the CSRF
  token, the same technique EA's original investigation used for its opaque
  Avature facet IDs. Not scraper-ready; `platform` tentatively "Uber
  (custom)" pending that follow-up — do not record a third-party vendor name
  without further confirmation.

### Airbnb, Databricks, Stripe scraping approach (investigated 2026-09-19)

All three turned out to be **Greenhouse** under the hood despite each having
a different custom front-end. In all three cases the public,
unauthenticated Greenhouse Board API works directly and is far cleaner than
scraping the custom front-end HTML:
- `GET https://boards-api.greenhouse.io/v1/boards/<token>/jobs?content=true`
  — tokens confirmed: `airbnb`, `databricks`, `stripe`.
- `GET https://boards-api.greenhouse.io/v1/boards/<token>/departments` — full
  department tree with per-department job counts.
- **No pagination** — each call returns the complete current job list in one
  response (confirmed: Airbnb 168 jobs matching the site's own "168 open
  positions" figure; Databricks 878; Stripe 667).
- Per-job fields: `id` (stable numeric Greenhouse job id — use as
  `external_id`), `title`, `location.name` (free text, e.g. "Toronto,
  Canada" — no separate country code field), `departments[].name`,
  `absolute_url`, `updated_at`, `first_published` (true original post date,
  confirmed distinct from `updated_at`). **`requisition_id` is unreliable**
  — Stripe always returns the literal placeholder `"See Opening ID"`,
  Airbnb returns junk (`"MULTI"`/`"ONE"`); only Databricks has a real value.
  Use Greenhouse's own `id`, never `requisition_id`, as `external_id`.
- **Airbnb**: confirmed via the job-detail "Apply Now" embed script
  (`for=airbnb`). Department for category filter: **`Software Engineering`**
  (id `77`, 38 jobs). No country facet in the API — filter client-side on
  `location.name` containing `"Canada"`. Currently **0** jobs match Canada +
  Software Engineering simultaneously (verified: Canada jobs exist, just not
  in this department right now).
- **Databricks**: confirmed via its Gatsby `page-data.json` embedding a
  `allGreenhouseJob` GraphQL type and `gh_jid=` job URLs. Two SWE-relevant
  departments: **`Engineering`** (id `4001015002`, 54 jobs) and
  **`Engineering - Pipeline`** (id `4115423002`, 140 jobs). Same
  client-side `"Canada"` substring filter on `location.name`; real matches
  found (e.g. "Senior Software Engineer - Backend", Vancouver).
- **Stripe**: confirmed via an inline JSON blob on the site with
  `"listings":[{"greenhouseId":...}]` per job. **No single "Engineering"
  department** — Stripe's tree is ~192 deeply-nested numeric-prefixed teams
  (e.g. `"8512 Terminal - Eng"`). Practical filter: department name
  containing `"Eng"` (case-insensitive) and/or title containing
  `"Engineer"` — a heuristic, not an exact facet, since no clean category
  exists here. Confirmed 29 Canada matches with this approach.
- `platform` = **`"Greenhouse"`** for all three.

### SAP scraping approach (re-investigated 2026-10-02)

The original 2026-09-19 approach (parsing the Jobs2Web `/search/` page on
jobs.sap.com) stopped working when SAP rebuilt jobs.sap.com as a Next.js
app (Vercel, behind Cloudflare). `/search/` now 301s to `/en/jobs/`, and
plain httpx gets a 403. SAP's jobs are now split across two backends with
no overlap, and `scrapers/sap.py` reads both:

- **SuccessFactors classic RCM XML feed** (SAP's main job set, 769 postings
  worldwide, 10 in Canada):
  `career5.successfactors.eu/career?company=SAP&career_ns=job_listing_summary&resultType=XML`.
  This is the same feed as Canada Life's and ATS's, but SAP's includes the
  custom fields "Work Area", "Country" and "Internal Posting Location", plus
  `ReqId` and `Posted-Date`. That's everything the scraper needs in one
  ~11 MB response, so no detail pages are fetched. These jobs aren't on the
  new jobs.sap.com, so the job link is the classic RCM page
  (`...&career_ns=job_listing&career_job_req_id=<ReqId>`), which has a
  working Apply button. **`external_id` is now the ReqId**, not the old
  Jobs2Web numeric ID.
- **SmartRecruiters**, company `SAPITBusinessSysteme`: what the new
  jobs.sap.com actually lists (51 postings, all under the "SAP IT Business
  Systeme" entity). It's scoped by the "Board Area" custom field = "Product
  & Engineering". There were 0 Canada matches on 2026-10-02, but it's
  scraped in case SAP moves more postings over.
- Scope stays Work Area = "Software-Design and Development" (2 Canada jobs
  on 2026-10-02). Other tech-ish Work Areas in the feed, if the scope ever
  widens: "Information Technology", "Software-Development Operations",
  "Software-Research", "Software-User Experience", "Software-Quality
  Assurance".

### Snowflake scraping approach (investigated 2026-09-19)

- Real URL: `https://careers.snowflake.com/us/en`. Confirmed **Phenom
  People** (same family as RBC/BMO) via the `PHPPPE_ACT` cookie and
  `phApp`/`phApp.ddo` blob — but here the job list lives at
  `phApp.ddo.eagerLoadRefineSearch.data.jobs` (a different path than RBC's).
- **Category filter confirmed working**: `?category=Engineering` drops
  `totalHits` to exactly 96, matching the facet's own aggregation count.
- **No working country filter** — `country=Canada` is silently ignored;
  `location=` only works with an exact city-level string (e.g.
  `location=Toronto, Ontario, Canada` correctly returns 6 hits) — there's no
  country-level location facet. Practical approach: filter server-side by
  `category=Engineering`, then client-side on each job's own `country`
  field (present per job) — confirmed a real match this way (`REQ18507`,
  country=Canada).
- Pagination: `from=N` in steps of 10, same convention as RBC.
- Fields: `reqId` (human-readable, stable, e.g. `"REQ20118"` — use as
  `external_id`), `title`, `country`, `city`, `category`, `department`,
  `postedDate` (real ISO date), `applyUrl`.
- **Every job's `applyUrl` points at `jobs.ashbyhq.com/snowflake/<uuid>`
  with `"externalApply": true`** — Snowflake's real underlying ATS is
  **Ashby**, not Workday; the Phenom front-end is purely a listing/branding
  layer, same relationship pattern as RBC/BMO/Manulife's Phenom-front/other-ATS-apply.
- `platform` = **`"Ashby"`**.

### Metrolinx scraping approach (investigated 2026-09-19)

- Real URL: `https://www.metrolinx.com/en/about-us/careers` links out to
  `https://ehtc.fa.ca2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1`
  — **Oracle Fusion Cloud Recruiting** (distinct from the older Oracle
  Taleo product, and a different Oracle Cloud pod than Oracle Corp's own
  careers site above).
- Public, unauthenticated REST API confirmed:
  `GET https://ehtc.fa.ca2.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations,flexFieldsFacet.values&finder=findReqs;siteNumber=CX_1,facetsList=LOCATIONS%3BWORK_LOCATIONS%3BTITLES%3BCATEGORIES%3BORGANIZATIONS%3BPOSTING_DATES%3BFLEX_FIELDS,limit=25,offset=0,sortBy=POSTING_DATES_DESC`.
  **The `expand=requisitionList...` param is required on every page** — omitting
  it silently returns facets with no `requisitionList` at all (looks like an
  error but isn't).
- **No country filter needed** — the `locationsFacet` shows a single
  `"Canada": 38` bucket for all 38 currently-open jobs (expected for an
  Ontario transit agency).
- **No dedicated tech/IT category currently exists** — `categoriesFacet`
  only reflects the live result set (Management, Administrative and
  Clerical, Project Management, etc.), no "Technology"/"IT" bucket right
  now. One job title (`"Manager, I&IT Project Management Office"`) hints at
  Metrolinx's internal `"I&IT"` naming convention, filed under "Project
  Management" rather than a distinct tech category. Given only 38 total
  jobs (already Canada-only), recommend pulling all of them and either
  keyword-matching titles for `I&IT`/`IT`/`Software`/`Developer`/`Systems`,
  or skipping category filtering and recording the free-text `Category`
  as-is — same "no cross-company normalization" convention as elsewhere.
- Pagination: `offset`/`limit` in the query string, page size 25, confirmed
  a real non-overlapping second page.
- Fields: `Id` (stable numeric requisition ID, use as `external_id`),
  `Title`, `PostedDate` (real absolute date), `PrimaryLocation`,
  `WorkplaceType`. `JobFamily`/`JobFunction`/`Department`/`Organization`
  are `null` on every job sampled — don't rely on them.
- `platform` = **`"Oracle Recruiting Cloud"`**.

### Eclipse Automation — investigation blocked by third-party outage (investigated 2026-09-19)

- Real URL `https://www.eclipseautomation.com/careers/` links out to
  `https://jobs.dayforcehcm.com/en-CA/eclipse/CANDIDATEPORTAL` — **Dayforce**
  (Ceridian's HCM/ATS product), company code `eclipse`.
- **Could not verify anything beyond the platform identity**: every request
  to `jobs.dayforcehcm.com` (both locale variants, with/without a browser
  UA, and even unrelated control tenant codes) redirected to
  `.../en-CA/systemUnderMaintenance`, whose body states Dayforce-powered
  career sites are undergoing scheduled maintenance platform-wide — retried
  multiple times, still down each time. This is a Dayforce-wide outage, not
  specific to Eclipse's tenant.
- **Needs a follow-up pass once Dayforce's maintenance window ends**, using
  the same method as everywhere else here (check for a JSON API vs.
  server-rendered HTML, confirm country/category filter params, confirm a
  stable job ID and posted-date field). Not scraper-ready.
- `platform` = **`"Dayforce"`** (confirmed platform identity; nothing else
  about it is confirmed).

### Meta, Amazon, Google, Apple, Microsoft, IBM, Canonical scraping approach (investigated 2026-09-19)

Investigated via real HTTP requests, plus a temporarily-installed
Playwright/Chromium session where a plain fetch didn't reveal the real API
(same pattern as EA's original investigation) — used only to observe
network calls or bypass a block, not part of the eventual scraper except
where noted for Meta.

- **Meta** — `metacareers.com` returns **HTTP 400 to every plain curl
  variant tried** (headers didn't matter) — a client-fingerprint-level
  block (TLS/HTTP2 fingerprint, not a WAF page), confirmed bypassed
  trivially by a real/headless Chromium (200 OK, real content). The real
  API is `POST https://www.metacareers.com/graphql`, but **the request body
  carries ~10 Meta-internal anti-automation tokens minted by the page's own
  JS on load** (`lsd`, `jazoest`, `__hs`, `__dyn`, `__csr`, etc.) — these
  are session-bound, not hardcodable secrets. **This means Meta cannot be
  scraped with lightweight periodic HTTP calls at all** — unlike every
  other company in this project, it would need a full Playwright browser
  session on every scrape run. Category facet: `team_display_name`,
  "Software Engineering" is one of ~25 values. Location facet is per-city,
  not per-country (`montreal`, `toronto`, `vancouver`, `ottawa`,
  `canada-remote`, `sturgeon-county-dc`, each carrying `"country":"Canada"`)
  — would need to pass all of these IDs together. Fields: `id` (stable
  numeric string, use as external_id), `title`, `locations[]` (display
  strings, not IDs), `teams`. **No posted-date field at all** — falls back
  to `first_seen_at`. Pagination not fully determined (unfiltered query
  returned all 989 jobs in one response). `platform` =
  **`"Meta Careers (custom, in-house)"`**.
- **Amazon** — `https://www.amazon.jobs/en/search.json`, a fully open JSON
  API, no bot-blocking at all, no auth needed. Confirmed working combined
  filter: `?category[]=software-development&country=CAN&result_limit=20&offset=0`
  → 179 hits. Note the asymmetric quirk: `category[]=` (array form) and
  `country=` (singular form) are the only forms that actually filter —
  `category=` singular and `country[]=` array are silently ignored, confirmed
  by testing all four combinations. Pagination: `offset`/`result_limit` in
  the query string. Fields: `id_icims` (legacy field name, but Amazon's
  system is not actually iCIMS — still the stable ID, use as external_id),
  `title`, `job_category` (exact match), `city`, `state`, `country_code`,
  `posted_date` (real parseable date), `job_path` (prefix with
  `https://www.amazon.jobs`). `platform` = **`"Amazon Jobs (custom,
  in-house)"`**.
- **Google** — `https://www.google.com/about/careers/applications/jobs/results`,
  fully open, no blocking, and **fully server-rendered in plain HTML** (an
  initial test query looked like a JS-only SPA with 0 results, but that was
  a bad query — confirmed real server-rendered data with a working query).
  Confirmed working request: `?location=Canada&q=%22Software%20Engineer%22`
  → real matches directly in the curl'd HTML. (By 2026-11-10 that query
  matched nothing, since Canadian roles are titled "Software Developer";
  the scraper now reads every Canadian posting with no `q=`, see "Seventh
  wave and widening".) **No true category/team
  facet** — confirmed via Playwright that the UI's own "What do you want to
  do?" field just resolves to the same free-text `q=` quoted-phrase search,
  not a separate facet param, so category filtering has the same
  recall/precision caveat as EA's free-text approach. `location=Canada` IS
  a real facet (confirmed via the results-page location chip).
  Pagination: `page=N` (1-indexed), page size 20. Fields: stable numeric
  job ID from the `ssk` HTML attribute (also in the detail URL), title,
  location string(s), experience-level tag. **No posted date anywhere** —
  falls back to `first_seen_at`. `platform` = **`"Google Careers (custom,
  in-house)"`**.
- **Apple** — `https://jobs.apple.com/en-us/search?location=canada-CANC`
  (`canada-CANC` confirmed as Canada's location facet ID), fully open, no
  blocking, server-rendered via an embedded
  `window.__staticRouterHydrationData` JSON blob (same "parse one big
  embedded blob" pattern as RBC's `phApp`, React-Router-flavored instead of
  Phenom). **No working URL-level category facet** — `team=`/`teams=`/
  `role=` params tried, none changed the result count; the only filtering
  param that works is free-text `search=`, with the same off-target-hit
  caveat as Google. **Recommended approach**: fetch `location=canada-CANC`
  unfiltered (34 jobs, `page=1,2`, page size 20), then filter **client-side**
  on the embedded JSON's `team.teamName == "Software and Services"` (present
  on every job object even though not exposed as a URL filter) — exact
  precision without the free-text noise. Fields (from
  `loaderData.search.searchResults[]`): `id` (stable, use as external_id),
  `postingTitle`, `postDateInGMT` (real ISO datetime — use as posted_date),
  `team.teamName`/`teamCode`, `locations[].name`/`countryName`, `reqId`.
  Apply happens directly on `jobs.apple.com`, no external ATS. `platform` =
  **`"Apple Jobs (custom, in-house)"`**.
- **Microsoft** — real URL resolves to
  `https://apply.careers.microsoft.com/careers`. **Platform: Eightfold**,
  confirmed unambiguously via response headers (`x-ef-ns: smartapply`,
  `x-ef-req-endpoint`, `x-ef-trace-id`) and CSP referencing
  `docs.eightfold.ai`. The page is a client-rendered SPA; the real search
  API (`GET https://apply.careers.microsoft.com/api/pcsx/search?domain=microsoft.com&query=<text>&location=<text>&start=<offset>`)
  was found via Playwright network capture. Both `query` and `location` are
  plain free-text params, no opaque facet IDs — confirmed `location=Canada`
  alone returns 63 real Canadian jobs. **No working `department=` facet
  param** (silently ignored) — recommended approach is to fetch
  `location=Canada` unfiltered, then filter client-side on each job's own
  `department == "Software Engineering"` field. Pagination: `start=` offset,
  page size 10. Fields: `id`, `displayJobId`/`atsJobId` (human req number,
  recommend as external_id), `name` (title), `department`, `locations`,
  `postedTs` (real Unix timestamp), `positionUrl` (prefix with
  `https://apply.careers.microsoft.com`). `platform` = **`"Eightfold"`**.
- **IBM** — two distinct layers. **Search/discovery**:
  `https://www.ibm.com/careers/search`, backed by IBM's own custom
  Elasticsearch-backed index, not a third-party ATS — found via Playwright
  network capture: `POST https://www-api.ibm.com/search/api/v2` with raw
  Elasticsearch query DSL exposed directly to the client, **no bot-blocking
  at all**, works with plain curl. Confirmed combined filter:
  `post_filter.bool.must = [{"term":{"field_keyword_08":"Software Engineering"}},{"term":{"field_keyword_05":"Canada"}}]`
  → 32 real Canadian software-engineering hits (of 379 global Software
  Engineering jobs, of 1884 total). Pagination: standard ES `size`/`from`
  in the POST body. Fields: `title`, `url` (→
  `https://careers.ibm.com/careers/JobDetail?jobId=<ID>`, numeric jobId is
  the external_id), `description`. **No posted-date field available at
  all** — falls back to `first_seen_at`. **Application/detail layer**:
  `careers.ibm.com/careers/JobDetail?jobId=<ID>` confirmed running on
  **Avature** (`<meta name="avature.portal.id">` etc., same ATS as EA) and
  protected by an **AWS WAF JS challenge** (curl gets `202 Accepted`,
  `Content-Length: 0`, `x-amzn-waf-action: challenge` — never returns
  content; a real/headless Chromium passes through automatically by
  executing the challenge). This layer is unnecessary to touch since the
  search-index layer already provides everything needed (and has no posted
  date to offer anyway). `platform` = **`"Avature"`** (the actual
  application system of record), noting job discovery goes through IBM's
  own Elasticsearch API instead of Avature's own search — analogous in
  spirit to Manulife's two-tier finding, though here both tiers are IBM's
  own domains.
- **Canonical** — `https://canonical.com/careers` embeds
  `job-boards.greenhouse.io/canonical/jobs/<id>` links — **Greenhouse**,
  confirmed directly. API: `GET https://boards-api.greenhouse.io/v1/boards/canonical/jobs?content=true`
  → 304 jobs, no bot-blocking, no auth, no pagination needed. **No clean
  Canada facet** — Canonical is remote-first; `offices[].name` values are
  broad regional buckets (`"Home Based - Americas"`, etc.) plus one literal
  `"Office Based - Toronto, Canada"`. Most Canada-based remote engineers
  would actually be filed under the country-agnostic `"Home Based -
  Americas"` bucket (which also includes the US and Latin America), so a
  strict Canada filter using only the office field would under-count — a
  real, confirmed data-shape limitation to document as a caveat, not a bug.
  **No single "Software Engineering" department either** — confirmed
  separate sub-departments (`"Charm Engineering"`, `"Cloud Engineering"`,
  `"Devices Engineering"`, `"SRE"`, `"SaaS Engineering"`, `"Web
  Engineering"`, etc.) — a scraper would need to match against this whole
  set rather than a single exact string. Fields: `id` (numeric, stable,
  use as external_id), `title`, `absolute_url`, `location.name`,
  `departments[].name`, `offices[].name`, `first_published` (true original
  posting date, better than `updated_at`). `platform` = **`"Greenhouse"`**.

### Shopify, Thomson Reuters, Salesforce, Autodesk, Sun Life scraping approach (investigated 2026-09-25)

- **Shopify** — real ATS is **Ashby** (jobs link as
  `shopify.com/careers?ashby_jid=<uuid>`), but there's no public Ashby board
  (posting API 404s for every plausible slug; Greenhouse/Lever 404 too).
  The careers site is a React Router app, and each page's loader data is
  available on its own at `<page>.data`, in React Router's "turbo-stream"
  encoding (a flat, index-referenced JSON array), which
  `scrapers/shopify.py` decodes. **Re-done 2026-11-02**: the job list moved
  from `/careers.data` to `/careers/jobs.data` (`roles[]`: `id` UUID =
  external_id, `disciplineSlug`, `href`, no date), so the scraper fetches
  each "engineering-data" role's `<href>.data` for its `jobPosting`
  (`teamName`, `publishedDate`, `locationIds`) and `locations`. The UUIDs
  didn't change, so existing rows still match. **Canada caveat**: all 44 Engineering postings are
  listed only under the remote region "Americas", with no Canadian city, so
  the scraper matches "Americas" as well as any Canadian location. This is
  the same limitation as Canonical. `platform` = **`"Ashby"`**.
- **Thomson Reuters** — Workday, `thomsonreuters.wd5.myworkdayjobs.com/External_Career_Site`.
  Category facet is a custom field
  `CF_Job_Posting_Anchor_Job_Category_EEB_Extended`, "Technology Careers" =
  `9276a62d4e68100204e60c54e1cc0001`; `Location_Country` Canada = shared
  `a30a87ed…` ID → 53 jobs. **`bulletFields` is `[cities, provinces, reqId]`**:
  the req ID is the *last* element here, not the first, and
  `locationsText` is null, so location comes from the detail endpoint.
- **Salesforce** — Workday, `salesforce.wd12.myworkdayjobs.com/External_Career_Site`.
  `jobFamilyGroup` "Software Engineering" = `14fa3452ec7c1011f90d0002a2100000`;
  country facet has a long custom-field name
  (`CF_-_REC_-_LRV_-_Job_Posting_Anchor_-_Country_from_Job_Posting_Location_Extended`)
  but uses the shared Canada ID. Currently only 1 match. I cross-checked that
  against passing every "Canada - <city>" `locations` value and got the same
  result, so it's genuinely 1.
- **Autodesk** — Workday tenant `autodesk.wd1.myworkdayjobs.com`, site `Ext`
  (confirmed by current public Toronto job links). During investigation the
  CXS API returned `404 not found: Job_Posting_Site_ID=Ext` and the web page
  302'd to `myworkday.com/wday/drs/outage?t=autodesk&s=ext`, which is a
  Workday outage/maintenance redirect for this tenant. `autodesk.com/careers`
  itself is Akamai-403'd. **Retry the CXS facet discovery once the outage
  clears.** (Its separate `uni` site does respond: 27 student jobs.)
- **Sun Life** — Workday, `sunlife.wd3.myworkdayjobs.com/Experienced-Jobs`.
  No `jobFamilyGroup`; `jobFamily` values "IT - Application Development"
  (`b18e449d87914e8db756066e35d5f247`), "IT - Technology Services"
  (`fc46f3fb6ab24457be62e0b15c2c0101`), "IT - Digital Development"
  (`9d42de6b15aa0173c155daaa6201da7f`) + `Location_Country` Canada → 17
  jobs. Location from the detail endpoint (multi-location "3 Locations"
  placeholder in the list, same as Manulife).

### Shared ATS helpers (added 2026-09-25)

Per-platform helpers live in `scraper/scrapers/`, and every company on a
shared ATS uses one, so its module is just config + its investigation
notes (docstring). **A new company on one of these platforms should be a
small config module calling the helper**, not a copy of another company's
scraper. Each helper's docstring explains the API and the per-tenant hooks
(`job_filter`, `category_fn`, etc.):

- `workday_cxs.py` — Workday CXS (list + per-job detail). Takes `jobReqId`
  from the detail endpoint as `external_id` (the req ID's position in
  `bulletFields` varies by tenant). Shows Canadian locations first when a
  posting also has `additionalLocations`, because a country facet matches
  a posting if *any* of its locations is in that country. `job_filter` can
  filter on the detail's `country.descriptor` for tenants that have no
  country facet.
- `greenhouse.py`: department matching walks the `/departments` tree (a
  parent name matches all sub-teams), with an optional exclude set. Canada
  is matched on `location.name` + `offices[]` by default, with a per-company
  override where offices are misleading (Dropbox, Geotab).
- `ashby.py` — `api.ashbyhq.com/posting-api/job-board/<org>`.
- `jobs2web.py` — SuccessFactors Jobs2Web (Scotiabank's layer): `/go/<cat>/<id>/`
  landing pages, or `/search/` + `startrow` (plus optional
  `search_params`, e.g. EY's country facet) when there are none. Only one
  Jobs2Web company scrapes at a time (`JOBS2WEB_LOCK`), and a 403/429 is
  retried with exponential backoff (30s doubling to 240s): with all of
  them in parallel, SAP's shared servers rate-limited the VPN exit for
  over 90s at 6am, and ICBC and U of T never got through (2026-11-13).
- `phenom.py` — `phApp.ddo` blob, `?category=` per request, or
  `all_jobs=True` to read a whole (Canada-only) listing once and scope it
  with `job_filter`.
- `paradox.py` — Paradox career sites' `/api/get-jobs` (Loblaw, Intact).
  The API sometimes returns 200 with zero jobs for a page that has some, so
  empty pages are retried and a short read raises.
- `dayforce.py` — Dayforce candidate portal JSON API (see Questrade below).
- `eightfold.py` — Eightfold `/api/pcsx/search` (Microsoft, Autodesk,
  Nvidia, PayPal).
  Liberty Mutual's and Netflix's older `/api/apply/v2/jobs` API is not
  covered.
- `oracle_recruiting.py` — Oracle Recruiting Cloud REST `findReqs` finder
  (Oracle, Metrolinx, JPMorgan Chase).
- `lever.py` — Lever postings API (Spotify).
- `smartrecruiters.py` — SmartRecruiters posting API (Ubisoft, Arista),
  scoped by a custom field.
- `talentbrew.py` — Radancy TalentBrew career sites (Intuit, Synopsys,
  Citi). `read_job_pages=True` takes the real req ID from each job page.
- `jibe.py` — iCIMS "Jibe" front-ends' `/api/jobs` (Kinaxis, AMD, KPMG).
- `gcjobs.py` — the federal GC Jobs site (Government of Canada,
  Statistics Canada, NRC), filtered by hiring organization.
- Still bespoke: the custom in-house sites (Amazon, Google, Apple, IBM,
  Meta, Shopify, Uber, Optiver, KPMG US, Y Combinator, DEV IT, TCS), SAP
  (SuccessFactors feed plus the SmartRecruiters helper), EA, National Bank
  and Two Sigma (Avature, but different page templates and date sources),
  Liberty Mutual and Netflix (Eightfold apply/v2), Deloitte (SuccessFactors'
  newer career site), Xanadu (HiBob), Vidyard (Kula), FreshBooks (Gem),
  Government of BC (hrsmart), TransLink (PeopleSoft), BC Centre for Ability
  (ADP), NASA (USAJOBS), lululemon (Avature keyword
  search), D-Wave (Rippling), ICES (BambooHR), Siemens (Avature), Accenture (its own API) and Allstate
  (Symphony Talent).
- `workday_cxs.py` retries a 429 after 10/30/60s. The wd3 host serves TD,
  CIBC, Sun Life and others, and rate-limits them together.
- Only Meta and Uber need a browser (Playwright) at scrape time; every
  other scraper is plain httpx. Both hold `base.BROWSER_LOCK`, so only
  one Chromium runs at a time.
- **Companies are scraped in parallel** (added 2026-10-02): `runner.py`
  runs 16 at a time in a thread pool, and writes each result to Postgres on
  the main thread, so a scraper must not keep mutable module-level state.
  `host_limits.py` caps in-flight requests at 4 per host and 8 across all
  `*.myworkdayjobs.com` tenants, so shared ATS hosts don't see a higher
  request rate. A full run went from ~690s to ~63s.
- `base.CANADA_PATTERN` is the shared free-text Canada matcher. It covers
  every province and territory (names, main cities, and whole-word codes),
  so "San Francisco, CA" doesn't match. SK/NL/PE/NB aren't matched as bare
  codes because they collide with other countries' codes (Slovakia,
  Netherlands, Peru, and the Dutch province Noord-Brabant, e.g. ATS's
  "Breda, NB, NL").
- Scope is all of Canada (plus the US for JPMorgan Chase only), never a
  single province. Workday tenants without
  a country facet pass every Canadian `locations` ID (re-checked
  2026-10-02: SOTI, Ontario Teachers', PayPal and Intel each have only
  Ontario locations, so their lists are complete).

### Data roles (added 2026-11-02)

Every scraper also picks up Canadian **data roles** (data scientist /
engineer / analyst, analytics, BI, statistics), whatever category or
department they're filed under, and each job gets a `field` of "Data" or
"Software".

- It's all keyed on the job title, in `scrapers/base.py`:
  `is_data_title` (`DATA_TITLE_PATTERN` minus `NOT_DATA_TITLE_PATTERN`,
  which drops "Data Center", "Data Entry", "Data Privacy", annotation and
  similar), and `job_field`, which `db.py` uses to set `jobs.field` on
  every upsert. A data title that also says "software" ("Software Engineer,
  Data Platform") counts as Software. Machine learning / AI titles count as
  Software unless they mention data.
- **Widened 2026-11-10** to ML and hands-on software titles as well: the
  scope check everywhere is `base.is_core_title`, a data title
  (`is_data_title`), an ML title (`ML_TITLE_PATTERN`: machine learning,
  ML, AI engineer/scientist, applied scientist, NLP, ...) or a software
  title (`SOFTWARE_TITLE_PATTERN`: software, developer, DevOps, SRE, full
  stack, QA analyst, ...; deliberately not bare "engineer"), minus
  `NOT_CORE_TITLE_PATTERN`. It found TD's ML engineers and scientists
  outside Technology Solutions, CIBC's and Cisco's developer co-ops filed
  under student categories, Scotiabank's AI engineers, and similar
  (~+250 jobs). `job_field` still uses only `is_data_title`, so ML and
  software titles stay "Software".
- Category facets aren't used for data: they differ per site, many sites
  have none, and a data role often sits in some other category (TD's Data
  Scientists are spread across business lines). Title matching works the
  same everywhere.
- **Sites whose scope is filtered client-side** (Greenhouse, Ashby, Lever,
  SmartRecruiters, Jibe, Dayforce, GC Jobs, Apple, Amazon, IBM, Meta, Uber,
  and the title-keyword modules) keep any Canadian job with a core title.
  Amazon, IBM, Meta and Liberty Mutual stopped sending their category
  filter for this and now read all Canadian postings.
- **Sites whose category filter runs on the server** (Workday facets,
  Phenom `category=`, Jobs2Web category pages, Oracle
  `selectedCategoriesFacet`, TalentBrew, Eightfold `filter_job_category`,
  EA) get a second keyword search for each of `base.CORE_SEARCH_TERMS`
  ("data", "analytics", "machine learning", "software", "developer"), same
  location filter, no category, keeping core titles (labelled "Keyword
  search"). These searches also match job descriptions, but they're
  sorted by relevance with title matches first, so paging stops at the
  first page without a core title. EA has no keyword search wired up, so
  it reads its full Canada listing instead.
- A module's own scope filter (`job_filter`, a title regex, etc.) is
  bypassed for core titles, but a Canada filter still applies.
- Scotiabank and RBC have no Canada filter (see their sections), and their
  data searches don't either.

### Job cities (added 2026-11-03)

`base.job_cities` turns each job's free-text `location` into a list of
Canadian city names, and `db.py` stores it in `jobs.cities` on every upsert.
Location strings come in every format ("TORONTO, Ontario, Canada", "Toronto,
ON, CA, M5H 1H1", "AMER - Canada - Ontario - Toronto - University Ave"):

- `CITY_PATTERNS` maps the common cities onto one name each, and folds
  neighbourhoods into their city (Kanata → Ottawa, North York → Toronto).
  Names shared with other countries' cities (London, Cambridge, Victoria,
  Hamilton, ...) only match next to a Canadian province.
- Any other place right before a province ("Kamloops, British Columbia",
  "DORVAL, QC") is taken as a city too (`OTHER_CITY_PATTERN`).
- "Remote" is added for remote, home-based and télétravail postings.
- Scrapers must keep **every** Canadian location in `location`, not the
  first few (Deloitte, Eightfold and FreshBooks used to cut it at 3), or
  the City filter misses those jobs. EY's own site truncates its list
  ("+15 more"), so EY can't be fixed.
- On 2026-11-03 this found a city for 92% of jobs. The rest are mostly
  "Canada"-only or non-Canadian locations.

### Job descriptions and relevance score (added 2026-11-10)

Each job gets a 0-100 relevance score against my resume, written by a
background worker in the web app (Vercel AI SDK), from the job's
description.

**Descriptions (scraper).** `jobs.description` is plain text from
`base.clean_description` (HTML stripped, one line per paragraph or list
item, capped at 20k chars). It's filled in one of two ways:

- **Inline**, where the listing response already has it: Workday CXS (the
  detail call it already makes), Greenhouse (`content`), Ashby, Lever,
  Jibe, Amazon, IBM (only a ~250-char teaser; the detail pages are behind
  a WAF), Xanadu (HiBob), Loblaw (Paradox) and ICES (BambooHR's detail
  endpoint). `db.py` keeps a stored description when an
  upsert sends none.
- **`scraper/descriptions.py`**, after every run: each active job without
  one is fetched **once** (failures retry on later runs, up to 3 attempts
  in `description_attempts`), so the daily run only fetches new jobs. It
  picks a fetcher by URL: Workday job links (the CXS detail, which also
  covers the Phenom sites whose links go to Workday; their trailing
  `/apply` is dropped), Oracle Recruiting (the
  `recruitingCEJobRequisitionDetails` REST resource), Apple (the page's
  hydration blob), GC Jobs (most postings only link out to the hiring
  organization's own site, which is followed); everything else goes to
  `fetch_generic`: schema.org JobPosting JSON-LD, then a Phenom
  `phApp.ddo` job blob (Bell, OpenText), then an embedded
  `"jobDescription"` JSON string (Dayforce), then the page's main
  description element. Meta and Uber are skipped (they need a browser),
  and TransLink's PeopleSoft links don't open a posting, so those are
  scored on their title.
- This pass never fails a run or writes `scrape_runs`. First full pass on
  2026-11-10: ~1,800 jobs in 4 minutes; with the inline ones, 90%+ of jobs
  had a description.
- `python main.py --once --company <slug>` (repeatable) scrapes just those
  companies, then runs the description pass.

**Scoring (web, `src/lib/scoring/`).**

- Two resumes: each job is scored against the one for its `field`
  (`RESUME_URL_SOFTWARE` / `RESUME_URL_DATA`, raw URLs of the `.tex` files
  in the public `ayushtvora/ayush-vora-resume` repo). `resume.ts` fetches
  them at most hourly into `resumes`, converting LaTeX to plain text and
  dropping the contact header (it doesn't help scoring and needn't go out
  with every request).
- `scoreJob.ts`: one structured-output call per job returning score,
  one-sentence reason, and up to 8 matched / missing skills. The prompt is
  a rubric with fixed anchors (90+ strong, 70s good, 50s stretch, under 30
  wrong field or level), weighing seniority first, then required skills,
  then domain. Jobs without a description are scored from the title and
  marked `score_basis = "title"`. Bump `PROMPT_VERSION` after changing the
  prompt, so every job is re-scored.
- **Enrollment rule** (added 2026-11-13): a posting (usually a co-op or
  internship) that requires current enrollment, e.g. in a bachelor's,
  and doesn't also accept recent graduates scores 0-25 when the resume's
  degree has already ended. The prompt now includes today's date so the
  model can tell. `PROMPT_VERSION` was deliberately **not** bumped, so
  scores from before stayed as they were; only jobs scored afterwards
  (new ones, or re-scored after a resume change) use the rule.
- `worker.ts`, started by `src/instrumentation.ts` when the server starts
  (only if a resume URL and the provider's key are set): scores one job at
  a time at `SCORING_RPM`/min, newest postings first, only jobs in the
  default view (active, not applied, will apply), in priority order (see
  below). A job is scored once,
  and again only when its `score_key` (hash of its field's resume, the
  model and `PROMPT_VERSION`) changes, so editing one resume re-scores
  only that field's jobs. It waits for the scraper's description pass
  (description present, a failed attempt, or the job 12h old), and
  re-scores a title-only score once a description turns up. On a 429
  it waits until the time the error gives (Gemini's `retryDelay`, or a
  `Retry-After` header), otherwise 5 minutes; on a 5xx 1 minute. A job that
  fails 3 times otherwise is skipped until restart.
- **Free-tier limit**: Gemini's free tier allows **500 requests per day
  per model** (`GenerateRequestsPerDayPerProjectPerModel-FreeTier`,
  resetting at midnight Pacific), shared by every use of the same key.
  The worker then shows "Daily quota ... is used up; scoring resumes
  around <time>" and sleeps until then. The first ~3,200-job backlog
  takes about a week at that rate; after that, a day's new postings fit
  easily (~85 new jobs a day, ~115 on weekdays, as of 2026-11-10).
- **Queue order** (`priority.ts`, added 2026-11-10): before scoring, the
  worker gives every job ready to score a `score_priority`, a cheap local
  estimate of its score: a senior/lead/manager title counts against it, a
  junior/intern/new-grad title for it, then fewer years of experience
  required, resume skills mentioned in the description, and word overlap
  with the resume. Jobs are scored highest priority first (then newest
  first). On the first 328 Gemini scores (12 of them 70+), this ordering
  put 11 of the 12 in its top 20%, against ~2 for a random order. The
  weights were fitted on that small sample. Bump `PRIORITY_VERSION` after
  changing the heuristic; a resume change recomputes it too.
- **Referrals** (added 2026-11-12, `src/lib/referral.ts`): jobs at a
  company with `companies.referral = true` show and sort with +10 on their
  score (capped at 100, marked with a superscript "R"; `jobs.score` keeps
  the model's own score, so changing the list never re-scores), and get
  +2 on their queue priority. The referral list is part of the priority
  key, so changing it recomputes priorities. Set on 2026-11-12 for RBC,
  Manulife, Liberty Mutual, Mars, Eclipse, ATS, Accenture, BC Centre for
  Ability, DEV IT, Metrolinx, TCS and Symcor, plus TD and CIBC on 2026-11-13,
  and JPMorgan Chase and KPMG (Canada, not KPMG US) on 2026-11-22.
  (The Government of Ontario
  isn't scraped; see Ontario Public Service under "Fifth wave".)
- Model: `SCORING_MODEL=<provider>:<model>`, `google` or `anthropic`
  (AI SDK provider registry, `model.ts`). Default
  `google:gemini-3.5-flash-lite`, on the Gemini API free tier (an AI
  Studio key; a Google One or Claude Pro subscription doesn't cover API
  calls). Checked 2026-11-10: about 1s per job, and calibrated sensibly on
  a sample (intern 95, new grad 82, senior 35, principal 10).
  `gemini-2.5-flash-lite` is no longer offered to new keys, and
  `gemini-3.8-flash` was returning 503 "high demand". For paid,
  `anthropic:claude-haiku-5-5` with `ANTHROPIC_API_KEY` costs roughly
  $0.0005 per job.

### Fourth wave, batches 2–6 scraping approach (investigated 2026-09-25)

Company-specific findings. Each module's docstring has the full detail.

- **Ashby** (`cohere`, `wealthsimple`, `1password` orgs): no server-side
  filtering. Canada = address country or any secondary location. Cohere
  departments: "Engineering & Infra", "Modeling", "Inference" (excluding
  contract "Data Quality" annotation roles). Wealthsimple: "Data &
  Engineering". 1Password: "Technology" (mostly "Remote (United States |
  Canada)").
- **Greenhouse** (`faire`, `cloudflare`, `dropbox`, `pinterest`,
  `instacart`, `coinbase`, `geotab`, `d2l`):
  - Cloudflare's `location.name` is only "Hybrid"/"Distributed", so the
    city comes from `offices`.
  - Cloudflare's "Solution Engineering" is pre-sales, so it's excluded.
  - Dropbox's engineering sits under the top-level "EPD" org; "Product
    Team" is excluded.
  - Pinterest: the "Engineering, Product and Design (L2)" org minus Design
    and Core Product.
  - Instacart: everything under "Engineering" except Professional Services.
  - D2L's Lever board is stale (2019); Greenhouse is the live one.
- **National Bank** (`emplois.bnc.ca`, Avature like EA):
  - The area-of-interest field (`6472`) has AJAX-only option IDs, found
    with Playwright: 25044 IT, 25045 AI, 25047 Web & digital, 25059 BI &
    data.
  - The listing is a plain GET (`SearchJobs/?6472[]=…&listFilterMode=1`,
    `jobOffset` in steps of 20).
  - The RSS feed caps at 20 items (same as EA), so the posted date and
    category come from each detail page.
- **Intact / Clio / Arctic Wolf** (Workday): none of these tenants has a
  country facet, so Canada is filtered on the detail's `country`.
  - Intact's front-end `careers.intactfc.com` has its `/api/jobs`
    Akamai-403'd. Its apply links reveal the tenant
    `intactfc.wd3…/intactfc`.
  - Clio: clio.com is Cloudflare-403'd. The tenant is
    `clio.wd3…/ClioCareerSite`.
  - Arctic Wolf's tenant is `arcticwolf.wd1…/External`.
- **Interac** (`interac.wd3…/Interac`) and **Workday**
  (`workday.wd5…/Workday`) are plain Workday; Workday uses the shared
  Canada ID.
- **Canada Life**: the SuccessFactors classic RCM XML feed works
  (`career5.successfactors.eu/career?company=thegreatweP2&career_ns=job_listing_summary&resultType=XML`),
  but it has only title, req ID and date, and it isn't well-formed XML.
  The Jobs2Web site `jobs.canadalife.com/go/All-Jobs/9170201/` has a
  Department column, so the scraper filters on "Digital Technology".
  The same XML feed led to ATS Corporation's Jobs2Web site (see below).
- **Rogers**: Jobs2Web `/go/Digital-&-Technology/9547900/` (a second,
  stale ID 8824700 errors).
- **TELUS**: Jobs2Web `/search/` only.
  - **Zero tech postings as of 2026-09-25**: everything is retail, sales
    or health. Departments are matched by tech keyword so new tech roles
    get picked up.
  - `jobs.telusdigital.com` is TELUS Digital, a separate subsidiary.
- **Bell / OpenText**: Phenom front-ends with no `applyUrl` in the blob;
  the job pages reference SuccessFactors.
  - OpenText's `country` is ISO-3 ("CAN") and must be filtered
    client-side, since `country=` is ignored.
- **Questrade**: Dayforce, namespace `qfg`.
  - The search API 403s without a NextAuth CSRF token. Get it from
    `GET /api/auth/csrf` and send it back as `x-csrf-token`; that works
    from plain httpx.
  - The department filter `departmentId` takes a *single* int; it was
    found in the JS bundle.
  - Tech = departments prefixed "Technology :" / "TSS :".
  - Postings in Argentina and Israel are filtered out by
    `isoCountryCode`.
  - Dayforce was back up on 2026-09-25, which also unblocked Eclipse
    Automation (see below).
- **Ubisoft**: SmartRecruiters company `Ubisoft2`. `country=ca` filters
  server-side, and scope is the "Job Family" custom field (Software
  Development, Information & Systems, Data). English and French duplicate
  postings are both kept.
- **Kinaxis**: iCIMS behind a Jibe front-end, with open JSON at
  `join.kinaxis.com/api/jobs?page=N`. Filtered client-side on
  `country_code == "CA"` and category Engineering / Information Technology.

### ATS Corporation and Eclipse Automation, unblocked (2026-09-25)

- **ATS Corporation** (`scrapers/atscorp.py`):
  - The SuccessFactors classic RCM XML feed
    (`career5.successfactors.eu/career?company=atsP2&career_ns=job_listing_summary&resultType=XML`)
    has only titles and req IDs. But opening a job from it redirects to a
    **Jobs2Web** site, `jobs.atsautomation.com`. The earlier investigation
    only ever saw its root redirect into the classic RCM.
  - Category page: `/go/Engineering%2C-Design%2C-&-Technical-Services/4455701/`,
    86 jobs worldwide, 22 in Canada (Cambridge ON, Woodbridge ON, Montréal).
  - It uses the newer **tile** template (`li.job-tile`) rather than the
    table template, and its count marker reads "Showing X to Y of N".
    `scrapers/jobs2web.py` handles both.
  - Past the last page it keeps re-serving the final page, so a naive count
    inflates totals. The helper dedupes and stops when a page adds no new
    IDs.
  - A separate `/PA/` site is ATS's German brand.
- **Eclipse Automation** (`scrapers/eclipse.py`): Dayforce namespace
  `eclipse`, via `scrapers/dayforce.py`.
  - 48 postings, all Cambridge ON.
  - Only 3 departments are defined, and most postings (including "AI
    Software Engineer") have none. So jobs are filtered by title keyword
    (software/developer/engineer/IT/AI/data/SCADA/controls) instead of
    department.
- **Autodesk** (`scrapers/autodesk.py`): moved to **Eightfold** at
  `jobs.autodesk.com/careers` (the URL came from the user). The old
  Workday site `autodesk.wd1.myworkdayjobs.com/Ext` now 302s to Workday's
  outage page and its CXS API says the site ID doesn't exist, so don't go
  back to it. `autodesk.com/careers` is Akamai-blocked even to headless
  Chromium.
  - Same `pcsx` search API as Microsoft:
    `/api/pcsx/search?domain=autodesk.com&location=Canada&start=N`.
  - `department` holds payroll values here ("Non-Commission"), so scope
    comes from the repeatable `filter_job_category` param instead:
    development engineering, artificial intelligence, cybersecurity,
    technology. That was 7 of 16 Canadian jobs (62 worldwide) on
    2026-09-25.
  - `postedTs` is 0, so the date comes from `creationTs`.

### Fifth wave scraping approach (investigated 2026-09-25)

Each module's docstring has the details (board tokens, facet IDs, counts).
Things worth knowing across the batch:

- **Board names aren't always the company name**: Ada is `ada18`, League
  is `leagueinc`, Neo is `neofinancial`, Arista is `AristaNetworks`.
  DoorDash has per-region Greenhouse boards, and `doordashcanada` is the
  Canadian one (the US board's only "Canada" hits are Vancouver, WA).
- **Ashby `department` isn't always the discipline**: Hopper and Loopio
  put it in `team`, so `ashby.py` now takes `departments=None` plus a
  `job_filter`.
- **Workday tenants without a country facet** (Cisco, Mastercard, PayPal,
  Ontario Teachers') are filtered by passing every Canadian `locations`
  ID. That avoids fetching hundreds of detail pages (Cisco has ~670
  matching jobs worldwide). A new Canadian city on those tenants won't be
  picked up until its ID is added.
- **Tenants with no category facet** (ApplyBoard, Hydro One, Bank of
  Canada) filter by title keyword. Cadence keeps every Canadian posting.
- **Oracle Recruiting multi-category**: `selectedCategoriesFacet` takes
  semicolon-joined IDs (Nokia, Definity, Fortinet). Nokia's API lives on
  the pod host `fa-evmr-saasfaprod1.fa.ocs.oraclecloud.com`, not on
  jobs.nokia.com.
- **Currently empty, but working**: Datadog (no Canadian office), PayPal,
  ApplyBoard, Loblaw Digital (its Workday sites return 0 postings; since
  2026-11-10 it's scraped from careers.loblaw.ca instead), Vidyard
  and FreshBooks (no tech postings).
- **Figma caveat**: its postings' location says SF/NY, but 53 are tagged
  with a "Canada" office, and those are counted as Canada.
- **Newly seen platforms**:
  - HiBob (Xanadu): `GET /api/job-ad` with a `companyidentifier` header.
  - Kula (Vidyard): jobs embedded in the Next.js RSC payload.
  - Gem (FreshBooks): `api.gem.com/job_board/v0/<org>/job_posts/`, shaped
    like Greenhouse.
  - TalentBrew (Intuit, Synopsys): `/search-jobs/results` XHR, with the
    Canada GeoNames ID 6251999 as the country facet.
- **Not scraper-ready** (don't retry without new information):
  - **CGI** (`cgi.njoyn.com`) and **Ontario Public Service**
    (`gojobs.gov.on.ca`): both redirect every plain HTTP request to a
    Radware bot-manager challenge (`validate.perfdrive.com`).
  - **Tesla**: `tesla.com/cua-api/...` is Akamai "Access Denied".
  - **CN**: Cornerstone (`cn360.csod.com`). The page's anonymous token
    works against `us.api.csod.com/rec-job-search/external/jobs`, but every
    payload tried returned `totalCount: 0`. It needs a Playwright capture
    of the real search request, and Playwright couldn't launch in the
    sandbox this was investigated from.
  - (Siemens was on this list until 2026-11-22; see "Siemens, JPMorgan
    Chase and KPMG" below.)

### Sixth wave scraping approach (investigated 2026-10-02)

Each module's docstring has the details (board tokens, facet IDs, counts).
Things worth knowing across the batch:

- **Unblocked**:
  - **AMD**: careers.amd.com is an iCIMS Jibe front-end whose own
    `/api/jobs?location=Canada` is open JSON, so the WAF-protected iCIMS
    backend is never touched. Kinaxis moved onto the new `jibe.py` helper.
  - **Uber**: careers moved to `jobs.uber.com` with a plain GET search API
    (`/api/jobs/search/?page=N&pagesize=100`). Cloudflare blocks httpx
    (HTTP/1.1 and HTTP/2) by client fingerprint and also blocks headless
    Chromium's default UA, so `scrapers/uber.py` loads the page in
    Playwright with a normal Chrome UA and calls the API with `fetch()`.
- **Products, subsidiaries and divisions**: ChatGPT is OpenAI, Claude is
  Anthropic, PlayStation is Sony Interactive Entertainment (its own
  Greenhouse boards, separate from Sony Group's Workday). Slack's jobs are
  cross-posted to Salesforce's main Workday site, and RBC Borealis's tech
  jobs are in jobs.rbc.com's "Technology | Analytics | Research" category,
  so both are covered by existing scrapers.
- **Title-match scope**: Deloitte (no category data at all), EY (the
  service-line facet's values are AJAX-only), Netflix (Vancouver animation
  postings all share one department), PlayStation (departments are cost
  centres), and the government sites. These are heuristics; EY excludes
  "Tax" titles because its SR&ED practice posts "Tax Staff - IT".
- **Government**:
  - **GC Jobs** (`gcjobs.py`) is the whole federal list (~400 postings),
    read page by page in one session. NRC, StatCan and the Bank of Canada
    post there; Government of Canada excludes those three so each
    posting shows up once.
  - **BC Public Service**: hrsmart table. Titles start with a
    classification code, and "IS"/"ISL" are the Information Systems
    classifications.
  - **TransLink**: a PeopleSoft Candidate Gateway. More rows load by
    POSTing the page's hidden `IC*` form fields back with
    `ICAction=HRS_AGNT_RSLT_I$hdown$0`. PeopleSoft deep links don't work
    without a session, so jobs link to the search page.
- **No Canadian office (expected empty)**: Jane Street, Hudson River
  Trading, Two Sigma, Optiver (the scraper only queries offices from
  Optiver's own filter list that look Canadian), KPMG US (KPMG Canada is a
  separate firm), NASA (USAJOBS, US-only), Y Combinator (scraped as an
  employer, not its Work at a Startup board), DEV IT (Ahmedabad openings
  only so far).
- **DEV IT has no job IDs**, so its external_id is the first 16 hex chars
  of SHA-1(title|location), the first use of the made-up ID scheme.
- **Not scraper-ready — Citadel**: citadel.com is behind a Cloudflare
  challenge. Plain HTTP gets 403, and even headless Chromium only gets
  through on `/careers/open-opportunities/` itself; its category pages,
  `/page/N/` and query-string filters all stay on "Just a moment...". Only
  the first 10 postings are reachable, and the office filter lists no
  Canadian office anyway. Don't retry without new information.

### Symcor and TCS (investigated 2026-11-10)

- **Symcor** (`scrapers/symcor.py`): Dayforce namespace `symcor`, via
  `dayforce.py`. 4 postings, all Mississauga. Scope is departments whose
  name looks technical ("Architecture", "Development - Data"); "Product"
  and "Stationery Support Group" are left out. Descriptions come through
  `fetch_generic`'s Dayforce `"jobDescription"` path.
- **Tata Consultancy Services** (`scrapers/tcs.py`): TCS's own iBegin
  portal at `ibegin.tcsapps.com/candidate/next/` (the URL came from the
  user). `www.tcs.com` and `careers.tcs.com` are a flat Akamai "Access
  Denied" even to headless Chromium, and the old `ibegin.tcs.com` no
  longer resolves, but tcsapps.com isn't behind that WAF. (The Greenhouse
  board `tcs` is Thornbury Community Services, an unrelated UK care
  provider.)
  - `POST /api/en-CA/search/jobs` is a plain-httpx JSON API. It needs the
    `XSRF-TOKEN` cookie echoed as a `next-xsrf-token` header, plus
    `Origin`/`Referer` headers (without them every call 403s, including
    the detail GET). Page sizes are 10, 25 or 50 only.
  - The `en-CA` locale is the Canada filter: 161 postings on 2026-11-10,
    all in the "TECHNOLOGY" domain (the site's Function filter).
  - **No posted date** (only an apply-by deadline), so the date falls
    back to first_seen_at.
  - Descriptions come from `GET /api/en-CA/job/desc/<numeric id>`, via
    `descriptions.py`'s `fetch_tcs`, because the job pages are a
    client-rendered Angular app.

### Seventh wave and widening (investigated 2026-11-10)

**Widening the existing companies.** A dry run of every scraper (no DB)
plus targeted probes found these gaps, now fixed:

- **Separate early-career Workday sites**, found by probing common site
  names (`Campus`, `Student`, `University`, ...) on every tenant: CIBC
  `campus` (~25 Toronto tech/data co-ops and new-grad roles), Sun Life
  `Campus`, BlackBerry `Student`. They mix every field, so they're scoped
  by title. Mastercard's `Campus` had nothing in Canada.
- **ML and software roles outside the category** (TD ML scientists,
  developer co-ops under student categories): `is_core_title` and
  `CORE_SEARCH_TERMS`, see "Data roles".
- **Google** silently returned 0 software jobs: its quoted `q="Software
  Engineer"` search matches nothing because Canadian roles are now titled
  "Software Developer". It reads all ~56 Canadian postings by title now.
- **Loblaw**: both Workday sites report 0 postings; careers.loblaw.ca is
  now a **Paradox** site. `POST /api/get-jobs` (needs the cookies from
  loading `/jobs` first; `filter[category][0]=...`, `page_size` max 10).
  See `scrapers/loblaw.py`.
- **Adobe** gained its Information Technology and Research categories (it
  only has ~3 Canadian postings).
- Checked and genuinely empty, not broken: Oracle (17 Canadian postings,
  none software/data), Statistics Canada (only field data-collection
  clerks on GC Jobs), and the no-Canadian-office companies listed before.
- Cadence and Netflix failed once with transient errors (a posting moved
  mid-run; a 429) and passed on re-run.

**New companies**, each module's docstring has the details (tenant, facet
IDs, counts):

- Workday tenants found by probing `<tenant>.wd{1,3,5,10,12}` with likely
  site names: Capital One (`wd12/Capital_One`, Toronto location only),
  Citi (`wd5`, site literally `2`), Equifax, TransUnion, Morningstar,
  Allstate, Aviva, Moneris, Brookfield, Rakuten Kobo (`rakuten/Kobo`),
  Fidelity Canada (`fil/fidelitycanada`), Ontario Health (`oh/OH`, no
  category facet, under a hiring freeze), Samsung (`sec/Samsung_Careers`).
- **lululemon** is Avature with AJAX-only facet IDs (like EA), so it runs
  the site's `search=` keyword box per term and keeps Canadian core titles.
- **D-Wave** uses Rippling: `api.rippling.com/platform/api/ats/v1/board/<slug>/jobs`.
- **ICES** uses BambooHR: `<org>.bamboohr.com/careers/list`, and
  `/careers/<id>/detail` for the date and description.
- **UHN** posts on SmartRecruiters; its "VP Portfolio" custom field
  separates "Technology and Innovation" and "Data & Analytics" from the
  clinical roles.
- **Mars** (Mars, Incorporated, added 2026-11-11): careers.mars.com is
  Phenom, with every apply link going to Workday `mars.wd3/External`. The
  scope is the "Digital Technologies" and "Data, Analytics & Insights"
  job family groups. There's no country facet, so all 16 Canadian
  `locations` IDs are passed. Locations read "CAN-Ontario-Bolton" (city
  after province), so `mars.py` rewrites them to "Bolton, Ontario,
  Canada" for `job_cities`. Of 36 Canadian postings on 2026-11-11, none
  were in the tech groups; the keyword search found 1 data role.
- **Not scraper-ready** (don't retry without new information):
  - LinkedIn: careers.linkedin.com is 403'd and it has no public ATS board
    (its jobs are on linkedin.com itself).
  - Dialpad (careers page mentions Rippling, but there's no `dialpad`
    board; its Greenhouse board has no Canadian postings), Super.com
    (403; the Greenhouse board `super` is an unrelated company), Dapper
    Labs, Huawei Canada, Nielsen (jobs.nielsen.com doesn't resolve;
    NielsenIQ is scraped).
  - SickKids (career.sickkids.ca doesn't resolve from here), BC Hydro
    (app.bchydro.com portal), Vancity, TMU, SFU and the OSC: no ATS
    found from their careers pages or search results.

### Siemens, JPMorgan Chase and KPMG (investigated 2026-11-22)

Each module's docstring has the details.

- **Siemens** (`siemens.py`): Avature. Canada is `42386=812214`, and
  paging is `folderOffset` in steps of 6 (`jobOffset` is ignored). Scope is
  the R&D, IT and Cybersecurity job families plus core titles (18 of 97).
  Detail pages give the locations, date and description.
- **JPMorgan Chase** (`jpmorgan.py`): Oracle Recruiting Cloud,
  `jpmc.fa.oraclecloud.com` site `CX_1001`. **The only company that
  includes US jobs**, on request. Scope is the Technology and Data &
  Analytics functions plus core titles, **minus senior titles** (also on
  request, and only for this company): ~230 of 1,190 jobs, none of them
  Canadian on 2026-11-22 (its 17 Canadian postings were all other
  functions). Engineer II / III, Associate and Analyst titles stay.
  - `jobs.cities` stays Canadian-only, so `job_cities` ignores
    "City, ST, United States" items (Waterloo IA and Scarborough ME
    would read as Canadian). US jobs show their raw location and aren't
    in the City filter.
  - Deleted requisitions (`_ORA_DELETED` IDs) are still in the feed and
    are dropped.
- **KPMG** (`kpmg.py`): careers.kpmg.ca, Jibe, 446 postings, 62 in scope
  (IT and Digital categories, core titles, cyber/cloud/AI titles).
  robots.txt asks for a 5s crawl delay. `kpmgus` is a separate member firm
  and has no referral flag.
- Siemens and JPMorgan raise on a short read, so a partial page walk shows
  in the error banner and doesn't delete rows.

### Workday's Cloudflare block (investigated 2026-12-17)

Since 2026-12-02, `*.myworkdayjobs.com` has answered most requests with a
Cloudflare bot challenge: HTTP 429 with `cf-mitigated: challenge` and a
"Security Check / Enable JavaScript and cookies to continue" page. About 40
companies fail every day. It isn't a rate limit (nothing changed on our
side, and single requests are challenged from both the VPN and the home
IP), so the 429 retries in `workday_cxs.py` don't help. Most requests to
the wd10 and wd12 hosts (UBC, Salesforce, Capital One) still get through.
Failed scrapes don't touch existing rows, so those companies' jobs go stale
instead of disappearing.

We don't try to get past the challenge. Where a company also publishes its
jobs on its own career site, that site is scraped instead:

- **Moved**: Nvidia and PayPal (Eightfold), Cisco, Mastercard, OMERS and
  Mars (Phenom), Intact (Paradox), Citi (TalentBrew), Accenture
  (accenture.com's own `findjobs` API), Allstate (Symphony Talent's
  m-cloud.io API). All of them expose the Workday req ID, so
  `external_id` is unchanged and existing rows keep their applied state and
  score. The job link must be the company's own page, not `applyUrl`, which
  goes to Workday, where the description fetch is blocked too.
- **Own site only links to Workday**: TD (its m-cloud.io service is
  empty), CIBC, Interac, SOTI, BlackBerry, CAE, Canadian Tire, BCAA, Arctic
  Wolf, Workday, Sony, Samsung, Fidelity Canada, Thomson Reuters.
- **Own site blocks us too**: Manulife, Sun Life, GM (job list only),
  Equifax, TransUnion, Ciena, Clio, Moneris, Cadence, Ontario Teachers',
  Aviva, Intel, Morningstar.
- **Nothing found yet**: Kobo, ApplyBoard, Brookfield, Ontario Health.

Sections above that call a Workday tenant open were written before the
block.

## Deployment

- GitHub Actions runs on a **self-hosted runner installed on my personal
  server** (no SSH secrets needed). The workflow (`.github/workflows/deploy.yml`)
  runs on push to `main`: `docker compose build`, then
  `docker compose run --rm web npx prisma migrate deploy` (run *inside* the
  freshly-built `web` image, not on the bare host — the server has no Node.js
  installed, everything else on it is Docker containers, so migrations stay
  containerized too rather than installing Node just for this), then
  `docker compose up -d`.
- The checkout step disables `actions/checkout`'s default clean
  (`git clean -ffdx`) — that would otherwise delete the production `.env`
  (gitignored, sitting in this same checked-out directory) on every run after
  the first.
- `docker-compose.yml` defines all three services plus a named volume for
  Postgres data.
- Env vars (DB credentials, connection strings) via `.env` on the server, not
  committed to the repo.
- **Scraper traffic goes through AirVPN** (added 2026-11-02). The `vpn`
  service is a gluetun WireGuard tunnel to a Canadian AirVPN server, and
  `scraper` uses `network_mode: "service:vpn"`, so all of its outbound
  traffic (httpx and Playwright) leaves through it. web, db and the
  server's other containers use the normal connection. gluetun's firewall
  is a kill switch: if the tunnel drops, scrapes error out (and show up in
  the error banner) rather than leaking the home IP. AirVPN isn't
  installed on the host itself; the `arr-stack` project on the server has
  its own separate gluetun, and this project uses its own AirVPN device
  key because one key can't run two tunnels at once. gluetun's built-in
  DNS server doesn't resolve compose service names, so the `vpn` service
  maps `db` to `host-gateway` in its hosts file and the scraper reaches
  Postgres through db's published host port 5432 (keep that port
  published). VPN exit IPs get
  bot-blocked more often than a home IP, so if a scraper starts failing
  only behind the VPN, that's the first thing to suspect. GC Jobs is one:
  it drops connections from AirVPN's Toronto exit 104.254.90.162, so the
  `vpn` service is pinned to `SERVER_CITIES: Montreal`, whose two servers
  (Lacerta, Ross) both get through (2026-11-03).
- Access control: **Cloudflare Access** sits in front of the deployed `web`
  service (via a Cloudflare Tunnel or equivalent), restricting access to my
  own identity. The Next.js app itself implements no auth — it trusts that
  anything reaching it has already been authenticated by Cloudflare. This
  only applies to the deployed instance; local dev has no such gate.

## Local dev workflow

- `docker compose up --build` runs all three services locally (web, db,
  scraper) against a local Postgres volume — same compose file as production,
  just pointed at `.env.local` instead of the server's `.env`.
- For faster iteration on the web app, run Postgres in Docker
  (`docker compose up db`) but run Next.js on the host with `npm run dev`,
  pointed at that local Postgres via `DATABASE_URL`.
- Prisma migrations: `npx prisma migrate dev` to create/apply a migration
  locally and update the client; `npx prisma studio` to browse/edit data by
  hand during development.
- Seed data: a seed script (`prisma/seed.ts` or similar) inserts a handful of
  fake companies/jobs, so the UI can be built and tested without repeatedly
  hitting RBC's real site.
- Scraper dev runs: the scraper entrypoint should support a `--once` flag (or
  equivalent) to run a single scrape immediately on demand, instead of
  waiting for the 6am schedule — needed for testing scraper changes locally.

## Environment variables

| Variable | Used by | Purpose |
|---|---|---|
| `DATABASE_URL` | web, scraper | Postgres connection string; must be consistent across both. |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | db | Initializes the Postgres container; `DATABASE_URL` is built from these. |
| `TZ` | scraper | Explicit timezone (e.g. `America/Toronto`) so the 6am schedule means local time, not UTC. |
| `NODE_ENV` | web | `development` locally, `production` on the server. |
| `RESUME_URL_SOFTWARE` / `RESUME_URL_DATA` | web | Raw URLs of the resumes Software / Data jobs are scored against (the `.tex` files in `ayushtvora/ayush-vora-resume`). Scoring is off when neither is set. |
| `SCORING_MODEL` | web | `<provider>:<model>` for scoring, `google` or `anthropic`; default `google:gemini-3.5-flash-lite`. |
| `SCORING_RPM` | web | Scoring requests per minute (default 10, under the Gemini free tier's limit). |
| `GOOGLE_GENERATIVE_AI_API_KEY` / `ANTHROPIC_API_KEY` | web | API key for the `SCORING_MODEL` provider. |
| `AIRVPN_WG_PRIVATE_KEY` / `AIRVPN_WG_PRESHARED_KEY` / `AIRVPN_WG_ADDRESSES` | vpn | WireGuard `PrivateKey`, `PresharedKey` and `Address` (IPv4 only) from an AirVPN Config Generator file for this project's own AirVPN device. |

- Local values go in a gitignored `.env.local` (or `.env` used only by
  `docker compose` locally); production values live in `.env` on the
  personal server, per the Deployment section — neither is committed.

## Conventions

- Language: TypeScript for web app, Python for scraper.
- ORM: Prisma (web app reads/writes Postgres, including migrations).
- Keep scraper and web app decoupled — they only interact through Postgres,
  never call each other directly.

## Open questions / next steps

- [x] Investigate RBC's careers site structure — see "RBC scraping approach"
      under Current scope above.
- [x] Scaffold Next.js app, Prisma schema, docker-compose.yml.
- [x] Set up self-hosted GitHub Actions runner on the personal server —
      installed as a systemd service (`~/actions-runner`), verified with two
      real deploys end-to-end (including catching and fixing a real bug in
      the scraper's scheduler startup). The app is up on the server at
      `localhost:3001` there (host port 3001 → container port 3000 — 3000
      was already taken by something else on the server); it isn't
      reachable at a public URL yet — that's
      the Cloudflare Tunnel/Access item below.
- [x] Confirm RBC's ATS platform name to populate `jobs.platform` — Workday.
- [x] Set up Cloudflare Tunnel public hostname for the deployed `web` service
      — live at `jobs.ayushtvora.com` (routed to `localhost:3001` via the
      existing host-networked `cloudflared` container on the server).
- [x] Set up Cloudflare Access in front of `jobs.ayushtvora.com` — verified
      the hostname now 302-redirects to the Cloudflare Access login page
      instead of serving the app directly.
- [x] Decide the exact deterministic external-ID scheme for sites without a
      stable job ID — the first 16 hex chars of SHA-1 of the lowercased
      "title|location" (first needed by `scrapers/devit.py`, 2026-10-02).
- [x] Build the RBC scraper module (`scrapers/rbc.py`) using the approach
      above, wire it into the runner + scheduler, and write the
      `scrape_runs` row per CLAUDE.md's scraper behavior section — verified
      end-to-end against the live site and local Postgres (see git history).
