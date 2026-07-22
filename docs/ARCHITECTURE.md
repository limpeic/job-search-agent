# Architecture

## File-by-file breakdown

### `backend/`

| File | Responsibility |
|---|---|
| `main.py` | Every HTTP endpoint. Owns routing and orchestration only — it wires `database.py`, `tailoring.py`, `chat.py`, and `sources/` together and enforces the manual-review gates (nothing here talks to SQLite or an AI API directly except through those modules). |
| `database.py` | The entire SQLite access layer: schema definition and migrations (`init_db()`), and every read/write query in the system. No other file imports `sqlite3` directly. |
| `resume.py` | Loads `resume_data.json` and computes its content hash — the hash is what lets cache invalidation detect "you edited your resume." |
| `tailoring.py` | The only file that calls Claude or DeepSeek for resume/fit content. Owns `build_ai_payload()` (PII stripping), both system prompts, and response parsing (including defensively stripping markdown code fences before `json.loads`). |
| `chat.py` | The two conversational chat features, both DeepSeek-only. `run_dashboard_chat()` runs a real tool-calling loop: DeepSeek decides for itself when to call the `get_postings` tool (a read-only summary — title, company, status, tags, fit score, dates) and the loop feeds results back until it has enough to answer. This is the one place in the codebase where the model chooses what data it needs rather than being handed it upfront — it has to answer arbitrarily many different questions and there's no way to predict in advance which fields any given one needs. `run_posting_chat()` skips tool-calling entirely: one posting's tailored resume JSON is already small enough to hand over directly as context, so a lookup loop would only add latency for nothing. Neither function has a write path — both can only read and explain. |
| `hashing.py` | One function, `compute_content_hash(title, company, url)` — the single dedup-hash implementation shared by the extension-import path, `/quick-fit`, and the discovery path, so all three can never silently compute different hashes for the same real posting. |
| `keywords.py` | Flat-file load/save for `search_keywords.json` — the user-managed keyword list a discovery scan searches. |
| `sheets_sync.py` | The only file that talks to the Google Sheets API. |
| `sources/base.py` | The `JobSource` abstract interface plus the shared `scan()` orchestration (concurrency, per-keyword failure isolation, within-source dedup) every source gets for free. |
| `sources/jobsdb.py` | The one concrete source today — wraps the Apify `blackfalcondata/jobsdb-scraper` actor. |
| `sources/__init__.py` | The `SOURCES` registry `main.py` loops over. |
| `static/common.js` | Shared frontend constants (`API_KEY`, `BASE_URL`) and rendering helpers (`escapeHtml`, `tagColor`, `renderFitResultHtml`, `renderTailoredResultHtml`) used by more than one page. |
| `static/dashboard.html` | Main list view: inline fit scores, tags, filtering/search, multi-select (bulk tag, compare), stats, sheet sync, and the discovery scan trigger. |
| `static/chat.html` | Dashboard-wide chat page — free-text Q&A over your tracked postings via `POST /chat`. |
| `static/posting.html` | Single-posting detail page: full description, fit section, tailored-resume generation, all tracker fields, and (once a tailored resume exists for that posting) an embedded chat scoped to it via `POST /chat/{posting_id}`. |
| `static/discovered.html` | The discovery review queue: approve/dismiss scraped postings before they become real tracked postings. |
| `static/settings.html` | Discovery keyword management. |

There is no frontend build step — every `static/*.html` file is plain HTML with an inline `<script>` block, loaded directly by the browser, calling the FastAPI backend with `fetch()`. `main.py` serves the whole `static/` directory at `/dashboard` via `StaticFiles`.

`POST /chat` and `POST /chat/{posting_id}` (both routed in `main.py`, logic in `chat.py`) hold conversation history in plain in-memory Python state — one global list for the dashboard chat, one dict keyed by `posting_id` for per-posting chats — with no database table behind either. That's a deliberate scope call: history resets on server restart and doesn't survive a page reload. Unlike a fit score or a tailored resume, a chat transcript isn't an artifact anything else in the system depends on — losing it costs nothing, so it wasn't worth a schema, a table, and the migration overhead that durability would add for a lightweight, demonstration-scoped feature.

### `extension/`

| File | Responsibility |
|---|---|
| `manifest.json` | Manifest V3 config — permissions, host permissions (JobStreet/JobsDB domains + `localhost:8000`), which pages `content.js` runs on, and the background service worker registration. |
| `content.js` | Injected directly into job posting pages. Scrapes fields via the page's `data-automation` attributes, and renders the "Import to Agent" / "Check Fit" buttons and the inline fit-results panel as real DOM elements on top of the page. |
| `background.js` | The service worker — the only piece with cross-origin `fetch` permission to `localhost:8000`. Relays `content.js`'s import requests to the backend with a hard timeout so the UI can never hang forever waiting on a response that never comes. |

## Data flow

### Import flow (extension → backend)

```
User on a JobsDB/JobStreet posting page
  → content.js scrapes title/company/description/salary/location/url from the DOM
  → click "Import to Agent"
  → chrome.runtime.sendMessage(...) to background.js
  → background.js POSTs to /import-posting (with the shared API key, and a 10s abort timeout)
  → main.py: compute_content_hash(title, company, url)
      → row with this hash already exists? → return {status: "duplicate"}, no insert
      → else → INSERT INTO postings, return {status: "saved"}
  → response relayed back through background.js to content.js
  → button reflects saved / duplicate / failed
```

### Fit-check flow (shared by the extension's Check Fit, the dashboard, and discovery triage)

This is the same logic path no matter which surface triggers it — it's what makes "the same posting always shows the same score everywhere" true.

```
title/company/description + url
  → compute_content_hash(title, company, url)
  → database.get_fit_cache(hash)
      → found, AND its stored resume_hash == the CURRENT hash of resume_data.json?
          → return the cached {fit_score, fit_reasoning, missing_skills} — no AI call
      → not found, or resume has changed since it was cached
          → tailoring.quick_fit_check(): build_ai_payload() strips PII → DeepSeek call → parse JSON
          → database.save_fit_cache(hash, score, reasoning, missing_skills, current_resume_hash)
          → return the fresh result
```

### Tailoring flow (`POST /tailor/{id}`)

```
combined_hash = sha256(resume_hash + tailoring_prompt_hash)
  → posting already has tailored_resume_json cached under this exact combined_hash?
      → return it immediately — no AI calls at all
  → else:
      → check fit_cache for this posting's content_hash
          → fresh (resume_hash matches)? reuse that fit score, only call Claude for the resume
          → else: call Claude (tailored resume) and DeepSeek (fit score) concurrently via asyncio.gather,
                   then save_fit_cache(...) with the fresh result
      → save_tailored_result(posting_id, result, combined_hash)
      → save_fit_result(posting_id, ...) — kept for historical/debugging visibility on the row itself
      → return the tailored resume JSON
```

`combined_hash` intentionally folds in *both* the resume hash and the prompt hash: editing your resume data should invalidate the cache, but so should editing the tailoring prompt in `tailoring.py` — otherwise a prompt change would never actually take effect for postings that were tailored before the edit.

### Discovery flow (`POST /scan-jobs` → review → approve/dismiss)

```
"Scan for Jobs" (dashboard)
  → POST /scan-jobs { max_results_per_keyword }
  → load saved keywords (keywords.py)
  → for each registered source in sources.SOURCES:
      → source.scan(keywords, max_results_per_keyword):
          → fetch(keyword, max_results) concurrently for every keyword (capped concurrency,
            one keyword's failure is logged and skipped, not fatal to the scan)
          → map(raw_item) each raw result into the shared posting schema
          → dedupe by url WITHIN this source's own results
  → main.py computes content_hash for every mapped item across ALL sources
  → drop anything whose hash is already in postings, already in discovered_postings,
    or already seen earlier in this same scan
      (this dedup runs BEFORE any DeepSeek call — a posting that's just going to be thrown
      away as a duplicate should never cost an API call)
  → survivors: INSERT INTO discovered_postings (never postings)
  → run the fit-check flow above for every newly inserted row, concurrently
  → user opens discovered.html — sees fit scores already computed, reviews each posting
  → Approve: INSERT the row into postings (carrying scanned_at as imported_at),
             DELETE it from discovered_postings
             (its fit score is already sitting in fit_cache under the same content_hash,
             so nothing needs to be recomputed on approval)
  → Dismiss: DELETE it from discovered_postings, full stop — it never touches postings
```

## Database schema

Two tables the pipeline reads/writes constantly, plus one for scraped-but-unreviewed results.

### `postings` — the real, tracked pipeline

| Column | Meaning |
|---|---|
| `id` | Primary key |
| `title`, `company`, `description`, `salary`, `location`, `url` | Scraped/entered posting fields |
| `content_hash` | `UNIQUE` — `sha256(title|company|url)`. The dedup key everything joins on. |
| `status` | Tracker state: `saved` / `applied` / `interview` / `rejected` |
| `tags` | Comma-separated string (not a join table — simple, and the dataset size never justified normalizing it) |
| `imported_at` | When the posting entered `postings` (either via the extension, or via discovery approval — `scanned_at` gets carried over as `imported_at` in that case) |
| `date_applied`, `interview_date`, `notes` | Tracker fields, editable from the detail page |
| `resume_file_path` | Path (relative to `static/`) to an uploaded actual resume file, if one was submitted for this posting |
| `fit_score`, `fit_reasoning`, `fit_missing_skills`, `fit_resume_hash` | Written by `/tailor` for historical visibility on the row, but **not** what's actually read back — see `fit_cache` below |
| `tailored_resume_json`, `tailored_resume_hash` | The cached full Claude output (JSON-encoded) and the `combined_hash` (resume + prompt) it was generated against |
| `required_skills`, `required_skills_prompt_hash` | Cached DeepSeek extraction of this posting's own required skills, used by the multi-posting comparison feature, invalidated the same hash-based way |
| `tailored_resume` | Legacy column, unused — superseded by `tailored_resume_json` |

### `fit_cache` — the single source of truth for fit scores

| Column | Meaning |
|---|---|
| `content_hash` | `PRIMARY KEY` — same formula as `postings.content_hash` |
| `fit_score`, `fit_reasoning`, `fit_missing_skills` | DeepSeek's fit assessment (missing_skills is a JSON-encoded list) |
| `resume_hash` | The hash of `resume_data.json` this result was computed against — a mismatch here is what triggers regeneration |

Both `list_postings_with_fit()` and `list_discovered_postings_with_fit()` (`database.py`) `LEFT JOIN` against this table and prefer its values over any same-named column on the row itself. This is why the row-level `fit_score` columns on `postings` exist but aren't the real answer — they're a write-time snapshot; `fit_cache` is the read-time truth, shared by every posting regardless of whether it arrived via the extension or via discovery.

### `discovered_postings` — scraped, unreviewed

| Column | Meaning |
|---|---|
| `id` | Primary key |
| `title`, `company`, `description`, `salary`, `location`, `url` | Same shape as `postings` |
| `content_hash` | `UNIQUE` |
| `posted_date` | The platform's own "posted on" date, if provided |
| `scanned_at` | When *this system* found it (becomes `imported_at` if approved) |

Deliberately has no fit columns of its own — exactly like `postings`, fit data is read by joining `fit_cache` on `content_hash`. A row here is invisible to every other part of the app (tags, stats, sheet sync, tailoring) until it's approved into `postings`.

## The two-AI-provider split, in more depth

| | Claude (`claude-sonnet-4-6`) | DeepSeek (`deepseek-v4-flash`) |
|---|---|---|
| Called from | `generate_tailored_resume()` | `quick_fit_check()`, `extract_required_skills()` |
| Triggered by | `POST /tailor/{id}` — once per posting you choose to tailor, then cached | `/quick-fit`, `/tailor` (as a fallback), discovery triage (every new discovered posting), `/compare` |
| Typical call volume | Low — a deliberate, human-initiated action | High — every imported or discovered posting gets scored; a single discovery scan can trigger dozens of calls |
| `max_tokens` | 3000 | 4000 |
| Output | Full structured resume rewrite + dual ATS/fit scores + gap analysis (`TAILORING_SYSTEM_PROMPT`) | A score + short reasoning + a list (`system_prompt` in `quick_fit_check`, `REQUIRED_SKILLS_PROMPT`) |

Both go through the same defensive parsing pattern in `tailoring.py`: strip a leading/trailing ` ``` ` fence (and a `json` language tag if present) before `json.loads`, since neither model reliably omits markdown formatting even when told to return "valid JSON only, no other text."

**Why DeepSeek's `max_tokens` is 4000, not smaller:** DeepSeek is a reasoning model — its hidden reasoning tokens count against `max_tokens` before it ever writes the visible answer. `extract_required_skills()` originally shipped with `max_tokens=1000`, which worked on short postings but silently produced an *empty* completion (and a `JSONDecodeError` at the parse step) on longer job descriptions, because the reasoning phase alone consumed the entire budget. Matching `quick_fit_check()`'s already-working `max_tokens=4000` fixed it. This is a real, encountered failure mode with this model family, not a defensive guess — worth keeping in mind before lowering it again for cost.
