# Job Search Agent

A personal, AI-assisted job search assistant. It imports job postings you find while browsing, scores how well you actually fit each one, generates a tailored resume for the ones worth pursuing, tracks your applications end to end with a live Google Sheets sync, and — optionally — goes out and finds new postings for you to review.

It was built to solve a real, ongoing job search, and along the way to learn Python (FastAPI, SQLite) and JavaScript (a Chrome extension, a small vanilla-JS frontend) by building something with actual daily use rather than a tutorial project.

**Nothing in this system applies to a job on your behalf.** Every AI output — a fit score, a tailored resume, a newly discovered posting — is something you review and act on yourself. The agent finds and prepares; you decide.

## What it does

### Browser extension
- Scrapes job postings directly off JobStreet/JobsDB pages you're already browsing (title, company, description, salary, location, URL) — no copy-pasting.
- **Import to Agent**: one click saves the posting to your tracker. Duplicate postings (same title/company/URL) are detected automatically and skipped.
- **Check Fit**: one click shows a live fit score and missing-skills breakdown right on the job posting page, before you even decide whether to import it.

### Resume tailoring (Claude)
- Generates a role-specific tailored resume: reordered and rewritten bullets (max 4 per role, always grounded in your real experience — never fabricated), a tailored summary, an ATS-match score, and a genuine-fit score.
- Includes a gap analysis in two parts: skills you *have* but aren't emphasizing enough for this posting ("underhighlighted"), and skills the posting wants that you don't have ("gaps") — the latter shown only as suggestions for what a resume line *could* say if you gain that experience, never written into the actual tailored resume.
- Results are cached per posting and only regenerate if your resume data or the tailoring prompt itself changes — not on every click.

### Fit scoring (DeepSeek)
- A fast, cheap 0–100 fit score with a short explanation and a list of missing requirements, used both by the extension's pre-import check and the dashboard's per-posting "Check Fit."
- Shared across the whole system through one cache, so a posting always shows the same score everywhere, regardless of which screen computed it first.

### Application tracking dashboard
- List view: every saved posting with its fit score inline (click to expand the reasoning + missing skills), color-coded tags, a tag filter, and a free-text search over title/company.
- Multi-select: bulk-tag several postings at once, or compare required skills across several selected postings (a frequency-ranked list of what actually shows up most across postings you're targeting).
- Per-posting detail page: full job description (auto-formatted into headers/paragraphs/bullet lists from the raw scraped text), the tailored resume, and tracker fields — status (saved/applied/interview/rejected), date applied, interview date, notes, custom tags, and an optional upload of the actual resume file you submitted.
- Tag-level rollup stats: saved/applied/interview/rejected counts per tag, so you can see at a glance how a given search track (e.g. a role type, or a company tier) is actually converting.

### Automated discovery (Apify)
- A manual **Scan for Jobs** button searches your saved keywords against JobsDB (one Apify run per keyword) and pulls back new postings.
- Every result is deduplicated against everything you already have — both your tracked postings and anything from a previous scan — before it's stored anywhere.
- New postings are immediately fit-scored (same DeepSeek pipeline as everything else), so by the time you look at them, the scores are already there.
- **Nothing from a scan enters your real tracker automatically.** Results land in a separate review queue; you explicitly Approve or Dismiss each one before it becomes a tracked, taggable, tailorable posting.
- Built with a small plugin-style architecture so a second job platform can be added later without touching the scan logic — see [docs/ADDING_A_SOURCE.md](docs/ADDING_A_SOURCE.md).

### Google Sheets sync
- One click pushes your tracker (title, company, location, salary, status, dates, notes, URL) to a Google Sheet — handy for checking your pipeline from your phone.
- Also syncs automatically in the background whenever you update a tracker field, so the sheet never really goes stale.
- Repeat syncs update existing rows in place rather than duplicating them.

### Conversational AI chat (DeepSeek)
- **Dashboard-wide chat** (`chat.html`): ask questions about your tracked postings in plain language — "which postings mention Power BI," "how many jobs have I applied to this week," "which tag has the best interview rate." It uses DeepSeek with tool-calling, so it queries your real posting data (title, company, status, tags, fit score, dates) before answering rather than guessing at numbers.
- **Per-posting chat**, embedded on a posting's detail page: once a tailored resume exists for that posting, ask about it directly — why a bullet's phrased the way it is, what a particular gap means, how the ATS and fit scores break down. Answers are grounded in that specific posting's tailored resume data.
- Both are **strictly read-only**. They can look things up and explain, but can't edit a tag, change a status, trigger a scan, or regenerate a tailored resume — anything that actually changes your data still happens through the existing buttons, not through chat.

## Architecture

```
Chrome Extension (vanilla JS)          FastAPI Backend (Python)              SQLite
┌─────────────────────────┐            ┌──────────────────────────┐        ┌──────────┐
│ content.js               │  fetch()  │ main.py — all routes      │  SQL   │ postings │
│  scrapes the page,        │──────────▶│ database.py — all queries │───────▶│ fit_cache│
│  renders inline UI         │           │ tailoring.py — Claude /   │        │ discovered│
│ background.js              │           │   DeepSeek calls          │        │ _postings │
│  relays to backend          │           │ chat.py — DeepSeek chat   │        └──────────┘
└─────────────────────────┘            │   (tool-calling + Q&A)    │
                                        │ sources/ — pluggable      │
                                        │   discovery platforms      │
                                        │ static/*.html — dashboard  │
                                        │   (served by the same app,│
                                        │   no separate frontend)   │
                                        └──────────────────────────┘
                                              │              │
                                       Claude API      DeepSeek API
                                    (tailoring only)   (fit scoring,
                                                       discovery triage,
                                                       + chat)
```

The extension is the *intake* side (getting postings in with zero manual data entry); the FastAPI backend is everything else — it also serves the dashboard directly as static HTML with a handful of `<script>` tags, no build step, no frontend framework. SQLite is a single file (`backend/job_agent.db`) — no server to set up.

### Why two AI providers?

The system deliberately splits AI work by how often it runs and how much the output quality matters:

- **Claude (Anthropic)** writes the one artifact a human actually submits to an employer — the tailored resume. It runs once per posting you choose to tailor (then the result is cached), so using a stronger, pricier model there is cheap in aggregate and the quality difference is worth it.
- **DeepSeek** handles everything high-volume, classification-like, or conversational rather than a one-shot piece of writing: scoring fit for *every* posting (imported manually or discovered automatically), extracting required-skill lists for comparison, and the chat features (dashboard-wide Q&A and per-posting resume discussion). A discovery scan alone can mean dozens of fit-scoring calls, and chat is naturally low-stakes, read-only back-and-forth — neither needs the nuance a submitted, human-facing resume does. A cheaper model keeps the recurring cost down across all of it.

More technical detail (exact models, prompts, and how the split plays out in each endpoint) is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Key design decisions

A few things that shape the whole codebase but aren't obvious just from reading individual files:

- **No auto-apply, anywhere.** The agent never submits an application. Every AI output requires a human decision to act on it — tailoring a resume doesn't apply it, and a discovered posting doesn't enter the real tracker without an explicit Approve click.
- **PII never reaches an AI API.** Before any resume data is sent to Claude or DeepSeek, `build_ai_payload()` (`backend/tailoring.py`) strips name, email, and phone — only summary, location, experience, projects, education, skills, certifications, and extra sections are sent.
- **AI is told never to fabricate.** Both the tailoring and fit-scoring prompts explicitly forbid inventing skills, metrics, or experience the resume data doesn't support. Gaps the posting wants but the resume doesn't show are surfaced as *suggestions* for what could be added later — never silently written into the actual tailored resume as if they were real.
- **Hash-based cache invalidation.** Fit scores and tailored resumes are expensive (API cost + latency) to regenerate, so both are cached and keyed on a hash of what actually determines the output — the resume data and the exact prompt text. Edit your resume, or edit the tailoring/fit prompt, and the cache for anything affected invalidates itself automatically; otherwise, clicking "Check Fit" or opening a posting a second time costs nothing.
- **Discovery has the same manual-review gate as the extension.** Scraped postings land in a separate `discovered_postings` table, entirely invisible to the main dashboard, tagging, stats, and sheet sync — until you explicitly approve them. This mirrors the same principle as the extension's import flow: the system finds things, you decide what actually becomes part of your tracked pipeline.

## Setup

### Prerequisites
- Python 3.10+
- Google Chrome
- An [Anthropic API key](https://console.anthropic.com/) (resume tailoring)
- A [DeepSeek API key](https://platform.deepseek.com/) (fit scoring)
- Optional: an [Apify API token](https://apify.com/) (automated discovery)
- Optional: a Google Cloud service account with the Sheets API enabled (application tracker sync)

### Environment variables
Set these in `backend/.env` (see `backend/.env.example`):

| Variable | Required for | 
|---|---|
| `ANTHROPIC_API_KEY` | Resume tailoring |
| `DEEPSEEK_API_KEY` | Fit scoring, discovery triage, skill comparison |
| `APIFY_API_TOKEN` | Automated discovery |
| `GOOGLE_SHEETS_CREDENTIALS_PATH` | Google Sheets sync — path to a service account JSON key |
| `GOOGLE_SHEET_ID` | Google Sheets sync — the target spreadsheet's ID |

### Install and run the backend

```bash
cd backend
pip install -r requirements.txt

cp .env.example .env                              # then fill in your API keys
cp resume_data.example.json resume_data.json       # then fill in your real resume
cp search_keywords.example.json search_keywords.json   # optional — or set via the Settings page later

uvicorn main:app --reload --port 8000
```

Open the dashboard at **http://localhost:8000/dashboard/dashboard.html**.

`resume_data.json`, `search_keywords.json`, `.env`, `backend/credentials/`, and `job_agent.db` all hold real personal data or secrets and are gitignored — they're never meant to be committed.

### Optional: Google Sheets sync
1. Create a Google Cloud project, enable the Sheets API, and create a service account.
2. Download the service account's JSON key into `backend/credentials/`.
3. Share your target Google Sheet with the service account's email address, with Editor access.
4. Set `GOOGLE_SHEETS_CREDENTIALS_PATH` (path to the key file, relative to `backend/`) and `GOOGLE_SHEET_ID` in `.env`.

### Optional: automated discovery
1. Sign up at [apify.com](https://apify.com/) and grab an API token.
2. Set `APIFY_API_TOKEN` in `.env`.
3. Add a few search keywords on the dashboard's Settings page, then use "Scan for Jobs."

### Load the Chrome extension
1. Go to `chrome://extensions`.
2. Enable **Developer mode** (top right).
3. Click **Load unpacked** and select the `extension/` folder.
4. Visit a job posting on JobStreet or JobsDB — you'll see "Import to Agent" and "Check Fit" buttons appear on the page.

If you reload the extension after making changes, refresh any already-open job posting tabs too — Chrome doesn't re-inject content scripts into tabs that were already loaded.

## Usage walkthrough

1. **Import** — browse to a job posting on JobsDB/JobStreet, click "Import to Agent." It's saved to your tracker; visiting the same posting again is a no-op.
2. **Check fit** — click "Check Fit" (on the page itself, or later from the dashboard). DeepSeek scores your real fit against what the posting actually requires and lists what's missing, in a few seconds.
3. **Tailor** — open the posting's detail page from the dashboard and click "Generate / Refresh Tailored Resume." Claude produces a tailored summary and rewritten bullets grounded in your real experience, plus an ATS score and a gap analysis you can act on.
4. **Track** — set status, dates, notes, and tags right on the same page; optionally attach the actual resume file you submitted.
5. **Discover** *(optional)* — save a few search keywords in Settings, click "Scan for Jobs." New matches get deduplicated against everything you already have and pre-scored, then wait for your review in the Discovered Jobs queue — approve the ones worth tracking, dismiss the rest.
6. **Sync** *(optional)* — click "Sync to Sheets," or just keep using the dashboard — tracker edits sync automatically in the background.
7. **Or just ask** *(optional)* — instead of clicking through the dashboard, use the Chat page (or the embedded chat on a posting's detail page) to ask about your data directly: "how many roles have I applied to this week," "why does this gap matter," "which tag's converting best." It's read-only — it can look things up and explain, but every actual change still happens through the buttons above.

## Further reading

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — file-by-file breakdown, data flow for each major operation, full database schema, and the AI-provider split in more depth.
- [docs/ADDING_A_SOURCE.md](docs/ADDING_A_SOURCE.md) — how to add a new job platform (Indeed, LinkedIn, etc.) to the discovery pipeline.
