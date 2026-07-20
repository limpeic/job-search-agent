# Adding a new job platform to the discovery pipeline

The discovery pipeline (`backend/sources/`) is built around one abstract interface, `JobSource` (`backend/sources/base.py`), so that adding a second platform — Indeed, LinkedIn, or anything else — never requires touching the scan logic, the dedup logic, or `main.py`. This doc walks through exactly how, using the real `JobsDBSource` (`backend/sources/jobsdb.py`) as the working example to follow.

## 1. What `JobSource` gives you for free

`JobSource.scan(keywords, max_results_per_keyword)` is a concrete method on the base class — every source inherits it unchanged. It already handles:

- **Concurrency** — every keyword is searched in parallel (capped at `MAX_CONCURRENT_RUNS = 5` simultaneous fetches, regardless of how many keywords are configured), so a scan across several keywords doesn't run them one at a time.
- **Per-keyword failure isolation** — if one keyword's search throws (a timeout, a bad response, whatever), it's logged and skipped; the rest of the scan still completes. One flaky keyword can't sink an entire scan.
- **Within-source dedup** — results are deduplicated by `url` before they're handed back, so if two keywords both surface the same posting, it's only returned once.

None of that is source-specific. You never reimplement it — you get it by inheriting from `JobSource`.

## 2. What you actually implement: `fetch()` and `map()`

A new source implements exactly two methods.

### `fetch(self, keyword: str, max_results: int) -> list[dict]`

Runs a search for **one keyword** against your platform's API/scraper of choice, and returns the raw results exactly as that platform gives them back to you — unmodified, unmapped. `scan()` calls this once per keyword and merges the results across all of them.

In `JobsDBSource.fetch()`, this means one HTTP call to an Apify actor with `query` set to the single keyword, `country: "HK"`, and the requested `max_results`, then returning the parsed JSON response as-is. Look at the real implementation for the exact shape (auth via a token from `.env`, a timeout, and raising a clear error on the documented 408-on-300s-limit case).

If your new source doesn't fit the "one HTTP call per keyword" shape — say, a platform where you'd rather batch multiple keywords into fewer requests — you can still implement `fetch()` to do whatever's natural for that platform's API. `scan()` only requires that `fetch(keyword, max_results)` returns *some* list of raw results for that keyword; how you get there is up to you.

### `map(self, raw_item: dict) -> dict`

Translates **one** raw result from your platform's own field names into the schema every part of this app expects:

```python
{
    "title": ...,
    "company": ...,
    "location": ...,
    "salary": ...,
    "description": ...,   # plain text, not HTML/Markdown
    "url": ...,            # the canonical/permanent URL for this posting
    "posted_date": ...,    # optional
}
```

`scan()` calls `map()` on every raw result, drops anything missing a `title` or `url` (the two fields the rest of the pipeline can't function without), then dedupes by `url`. Everything downstream of `scan()` — the cross-source dedup against your existing tracked/discovered postings, and DeepSeek fit-scoring — only ever sees this mapped shape, never the platform's raw response.

`JobsDBSource.map()` is a good template: it's a flat dict comprehension from the actor's field names (`salaryText`, `canonicalUrl`, `postedDate`, ...) to the schema above — no logic, just renaming.

## 3. Registering the source

Add one line to `backend/sources/__init__.py`:

```python
from .jobsdb import JobsDBSource
from .indeed import IndeedSource   # new import

SOURCES = [
    JobsDBSource(),
    IndeedSource(),   # new registration
]
```

That's the entire integration point. `main.py`'s `/scan-jobs` endpoint loops over `SOURCES` generically:

```python
for source in SOURCES:
    items = await asyncio.to_thread(source.scan, keywords, request.max_results_per_keyword)
    all_mapped.extend(items)
```

It has no `if source == "jobsdb"` branches, no platform-specific imports, nothing. **Adding `IndeedSource()` to that list is the only change `main.py` ever needs — it requires zero code changes to the endpoint itself.** That's the actual proof this architecture is extensible, not just a claim: the loop above was written before a second source ever existed, and it doesn't need to change when one is added.

## 4. Worked example: adding Indeed (hypothetical)

1. Create `backend/sources/indeed.py`:

   ```python
   import os
   import requests
   from dotenv import load_dotenv
   from .base import JobSource

   load_dotenv()


   class IndeedSource(JobSource):
       name = "indeed"

       def __init__(self):
           self.api_key = os.getenv("INDEED_API_KEY")

       def fetch(self, keyword, max_results):
           # Call whatever Indeed API or scraper you're using for this one keyword.
           # Return its raw response items as a list of dicts, unmodified.
           response = requests.get(
               "https://api.indeed.example/search",
               params={"q": keyword, "limit": max_results, "apikey": self.api_key},
               timeout=60,
           )
           response.raise_for_status()
           return response.json()["results"]

       def map(self, raw_item):
           return {
               "title": raw_item.get("jobTitle"),
               "company": raw_item.get("companyName"),
               "location": raw_item.get("formattedLocation"),
               "salary": raw_item.get("salarySnippet"),
               "description": raw_item.get("snippet"),
               "url": raw_item.get("jobUrl"),
               "posted_date": raw_item.get("datePosted"),
           }
   ```

2. Add `INDEED_API_KEY` to `.env` / `.env.example` if the new source needs its own credentials — each source manages its own auth however it wants; nothing in `JobSource` prescribes it.

3. Register it in `backend/sources/__init__.py` as shown in step 3 above.

4. Done. The existing "Scan for Jobs" button, the existing dedup-then-triage pipeline, and the existing Discovered Jobs review queue all pick up Indeed results automatically, indistinguishable from JobsDB ones except by whatever you put in their `title`/`company`/`description` fields.

LinkedIn (or any other platform) follows exactly the same three steps — only the contents of `fetch()` and `map()` change.
