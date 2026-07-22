from fastapi import FastAPI, Header, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing import Optional, List
import hashlib
import asyncio
import json
import os

from datetime import datetime, timezone

from database import (
    get_connection, init_db, get_posting_by_id, save_fit_result, save_tailored_result,
    get_fit_cache, save_fit_cache, list_postings_with_fit, get_posting_with_fit,
    update_posting_fields, get_all_tags, get_tag_stats, save_required_skills,
    get_all_known_content_hashes, insert_discovered_posting, list_discovered_postings_with_fit,
    approve_discovered_postings, dismiss_discovered_postings, delete_posting
)
from resume import load_resume_data, get_resume_data_hash
from sheets_sync import sync_tracker_to_sheet, delete_row_from_sheet
from hashing import compute_content_hash
from keywords import load_search_keywords, save_search_keywords
from sources import SOURCES
from tailoring import (
    generate_tailored_resume, quick_fit_check, get_prompt_hash, TAILORING_SYSTEM_PROMPT,
    extract_required_skills, REQUIRED_SKILLS_PROMPT
)
from chat import run_dashboard_chat, run_posting_chat

app = FastAPI()  # creates the app

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # fine for local personal use; tighten later
    allow_methods=["*"],
    allow_headers=["*"],
)

API_KEY = "your-personal-api-key-here"  # must match background.js exactly

init_db() # make sure the 'postings' table exists as soon as the server starts

class JobPosting(BaseModel): # defines the shape of the data you expect (marches what content.js extracts). Fast API auto-validates incoming JSON against this.
    title: Optional[str]
    company: Optional[str]
    description: Optional[str]
    salary: Optional[str]
    location: Optional[str]
    url: str
    importedAt: str

# hashlib.sha256(...): takes any input text and turns it into a fixed-length, unique-looking string (a "hash")
# same input -> akways the same hash. So if the same posting gets imported twice, it produces the identical hash both times, letting you detect the duplicate.
def make_hash(posting: JobPosting) -> str:
    return compute_content_hash(posting.title, posting.company, posting.url)

@app.post("/import-posting") # registers the endpoint your extension is POSTing to
def import_posting(posting: JobPosting, authorization: str = Header(None)): # authorization: str = Header(None) —-> pulls the Authorization header out of the request so you can check the API key matches

    if authorization != f"Bearer {API_KEY}": 
        raise HTTPException(status_code=401, detail="Invalid API key")
    
    content_hash = make_hash(posting)
    conn = get_connection()

    # parametrized query
    # the ? is a placeholder, and (content_hash,) fills it in
    # safely (prevents a security issue called SQL injection, where malicious text could otherwise break your query)
    # .fetchone() grabs one matching row if it exists, or None if not
    existing = conn.execute(
        "SELECT id FROM postings WHERE content_hash = ?", (content_hash,)
    ).fetchone()

    # If we already have this posting, stop here — don't insert a duplicate row.
    if existing:
        conn.close()
        return {"status": "duplicate", "message": "Already imported"}

    # INSERT INTO -> the SQL command to add a new row
    # using ? placeholders + a tuple of actual values, matched in the same order as the column list.
    conn.execute(
        """
        INSERT INTO postings (title, company, description, salary, location, url, content_hash, imported_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (posting.title, posting.company, posting.description, posting.salary,
         posting.location, posting.url, content_hash, posting.importedAt)
    )

    conn.commit()
    conn.close()



    return {"status": "saved", "title": posting.title} # the function prints what it receives and sends back a confirmatoin

@app.get("/postings")
def list_postings():
    return list_postings_with_fit() # fit_cache is the source of truth for fit_score/reasoning/missing_skills, not the postings columns

@app.get("/postings/{posting_id}")
def get_posting(posting_id: int):
    posting = get_posting_with_fit(posting_id)
    if not posting:
        raise HTTPException(status_code=404, detail="Posting not found")
    return posting

class PostingUpdate(BaseModel):
    tags: Optional[List[str]] = None
    status: Optional[str] = None
    date_applied: Optional[str] = None
    interview_date: Optional[str] = None
    notes: Optional[str] = None

TRACKER_SYNC_FIELDS = {"status", "date_applied", "interview_date", "notes"}

async def _background_sheet_sync():
    try:
        postings = list_postings_with_fit()
        await asyncio.to_thread(sync_tracker_to_sheet, postings)
    except Exception as e:
        print(f"Sheet auto-sync failed: {e}")

@app.patch("/postings/{posting_id}")
async def update_posting(posting_id: int, update: PostingUpdate):
    if not get_posting_by_id(posting_id):
        raise HTTPException(status_code=404, detail="Posting not found")

    fields = update.model_dump(exclude_unset=True)
    update_posting_fields(posting_id, **fields)

    if TRACKER_SYNC_FIELDS & fields.keys():
        asyncio.create_task(_background_sheet_sync())

    return get_posting_with_fit(posting_id)

@app.post("/sync-sheet")
async def sync_sheet():
    postings = list_postings_with_fit()
    try:
        return await asyncio.to_thread(sync_tracker_to_sheet, postings)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Sheet sync failed: {e}")

def _delete_resume_file(resume_file_path):
    if not resume_file_path:
        return
    file_path = os.path.join("static", resume_file_path)
    if os.path.exists(file_path):
        os.remove(file_path)

# Sequential on purpose (used by both the single and bulk endpoints): each
# deletion needs an up-to-date row-number lookup from the Sheet, and
# deleting a row shifts every row below it, so doing these concurrently
# would delete the wrong rows out from under each other.
def _delete_postings(ids):
    results = []
    for posting_id in ids:
        row = delete_posting(posting_id)
        if not row:
            results.append({"id": posting_id, "found": False})
            continue

        _delete_resume_file(row.get("resume_file_path"))

        sheet_row_removed = False
        try:
            sheet_row_removed = delete_row_from_sheet(row["content_hash"])["deleted"]
        except Exception as e:
            # Sheets sync is optional and best-effort — a posting that was
            # never synced, or a sheet that isn't configured, shouldn't block
            # the local delete that the user is actually waiting on.
            print(f"Sheet row delete failed for posting {posting_id}: {e}")

        results.append({"id": posting_id, "found": True, "sheet_row_removed": sheet_row_removed})
    return results

@app.delete("/postings/{posting_id}")
async def delete_posting_endpoint(posting_id: int):
    result = (await asyncio.to_thread(_delete_postings, [posting_id]))[0]
    if not result["found"]:
        raise HTTPException(status_code=404, detail="Posting not found")
    return {"id": posting_id, "sheet_row_removed": result["sheet_row_removed"]}

class DeletePostingsRequest(BaseModel):
    ids: List[int]

@app.post("/postings/delete")
async def bulk_delete_postings(request: DeletePostingsRequest):
    results = await asyncio.to_thread(_delete_postings, request.ids)
    return {
        "deleted": [r["id"] for r in results if r["found"]],
        "not_found": [r["id"] for r in results if not r["found"]],
        "sheet_removed_count": sum(1 for r in results if r["found"] and r["sheet_row_removed"])
    }

@app.get("/tags")
def list_tags():
    return get_all_tags()

@app.get("/tags/stats")
def tag_stats():
    return get_tag_stats()

RESUME_FILES_DIR = os.path.join("static", "resume-files")

@app.post("/postings/{posting_id}/resume-file")
async def upload_resume_file(posting_id: int, file: UploadFile = File(...)):
    if not get_posting_by_id(posting_id):
        raise HTTPException(status_code=404, detail="Posting not found")

    original_name = os.path.basename(file.filename or "")
    ext = os.path.splitext(original_name)[1].lower()
    if ext not in (".pdf", ".docx"):
        raise HTTPException(status_code=400, detail="Only .pdf and .docx files are accepted")

    os.makedirs(RESUME_FILES_DIR, exist_ok=True)
    stored_name = f"{posting_id}-{original_name}"
    file_path = os.path.join(RESUME_FILES_DIR, stored_name)

    with open(file_path, "wb") as f:
        f.write(await file.read())

    relative_path = f"resume-files/{stored_name}"
    update_posting_fields(posting_id, resume_file_path=relative_path)
    return {"status": "uploaded", "resume_file_path": relative_path}

class CompareRequest(BaseModel):
    posting_ids: List[int]

@app.post("/compare")
async def compare_postings(request: CompareRequest):
    if len(request.posting_ids) < 2:
        raise HTTPException(status_code=400, detail="Select at least 2 postings to compare")

    postings = []
    for pid in request.posting_ids:
        posting = get_posting_by_id(pid)
        if not posting:
            raise HTTPException(status_code=404, detail=f"Posting {pid} not found")
        postings.append(posting)

    prompt_hash = get_prompt_hash(REQUIRED_SKILLS_PROMPT)

    async def ensure_required_skills(posting):
        if posting.get('required_skills') and posting.get('required_skills_prompt_hash') == prompt_hash:
            return json.loads(posting['required_skills'])
        skills = await asyncio.to_thread(
            extract_required_skills, posting['title'], posting['company'], posting['description']
        )
        save_required_skills(posting['id'], skills, prompt_hash)
        return skills

    skill_lists = await asyncio.gather(*(ensure_required_skills(p) for p in postings))

    frequency = {}
    for posting, skills in zip(postings, skill_lists):
        for skill in skills:
            key = skill.strip().lower()
            if not key:
                continue
            entry = frequency.setdefault(key, {"skill": skill.strip(), "count": 0, "posting_ids": []})
            entry["count"] += 1
            entry["posting_ids"].append(posting['id'])

    ranked = sorted(frequency.values(), key=lambda e: e["count"], reverse=True)
    return {"total_postings": len(postings), "skills": ranked}

@app.get("/resume")
def get_resume():
    return load_resume_data()

from tailoring import build_ai_payload

@app.get("/test-payload")
def test_payload():
    resume_data = load_resume_data()
    return build_ai_payload(resume_data)

@app.post("/tailor/{posting_id}") # {posting_id} is the route path. this is a path parameter, meaning the actual ID gets passed in the URL itself, like /tailor/1
async def tailor_resume(posting_id: int):
    posting = get_posting_by_id(posting_id) # fetches that specific posting from your database
    if not posting:
        raise HTTPException(status_code=404, detail="Posting not found")

    resume_data = load_resume_data() # load your resume JSON
    resume_hash = get_resume_data_hash()
    prompt_hash = get_prompt_hash(TAILORING_SYSTEM_PROMPT)
    # Folds in BOTH hashes on purpose: editing resume_data.json should invalidate the
    # cache, but so should editing TAILORING_SYSTEM_PROMPT itself — otherwise a prompt
    # change would silently never take effect for postings already tailored before the edit.
    combined_hash = hashlib.sha256(f"{resume_hash}|{prompt_hash}".encode()).hexdigest()

    # Return cached result if resume hasn't changed since last generation
    if posting.get('tailored_resume_json') and posting.get('tailored_resume_hash') == combined_hash:
        return json.loads(posting['tailored_resume_json'])

    # Check the shared fit_cache first, same source of truth as /quick-fit
    content_hash = posting['content_hash']
    cached_fit = get_fit_cache(content_hash)

    if cached_fit and cached_fit['resume_hash'] == resume_hash:
        fit_result = {
            "fit_match_score": cached_fit['fit_score'],
            "fit_match_reasoning": cached_fit['fit_reasoning'],
            "missing_skills": json.loads(cached_fit['fit_missing_skills'])
        }
        tailored_result = await asyncio.to_thread(generate_tailored_resume, resume_data, posting)
    else:
        tailored_result, fit_result = await asyncio.gather(
            asyncio.to_thread(generate_tailored_resume, resume_data, posting),
            asyncio.to_thread(quick_fit_check, resume_data, posting['title'], posting['company'], posting['description'])
        )
        save_fit_cache(content_hash, fit_result['fit_match_score'], fit_result['fit_match_reasoning'], fit_result['missing_skills'], resume_hash)

    save_tailored_result(posting_id, tailored_result, combined_hash)
    save_fit_result(posting_id, fit_result['fit_match_score'], fit_result['fit_match_reasoning'], fit_result['missing_skills'], resume_hash)

    return tailored_result

class QuickFitRequest(BaseModel):
    title: str
    company: str
    description: str
    url: str

@app.post("/quick-fit")
def quick_fit(request: QuickFitRequest, authorization: str = Header(None)):
    if authorization != f"Bearer {API_KEY}":
        raise HTTPException(status_code=401, detail="Invalid API key")

    resume_data = load_resume_data()
    current_hash = get_resume_data_hash()

    content_hash = compute_content_hash(request.title, request.company, request.url) #  to identify "which posting is this"

    cached = get_fit_cache(content_hash) # checks if this posting's already been scored before
    if cached and cached['resume_hash'] == current_hash: # two conditions both need to be true: something was found, AND your resume hasn't changed since it was saved
        return {             # If both true → return the saved result directly, no DeepSeek call, Otherwise → run quick_fit_check fresh, then save_fit_cache(...) to store it for next time
            "fit_match_score": cached['fit_score'],
            "fit_match_reasoning": cached['fit_reasoning'],
            "missing_skills": json.loads(cached['fit_missing_skills'])
        }

    result = quick_fit_check(resume_data, request.title, request.company, request.description)
    save_fit_cache(content_hash, result['fit_match_score'], result['fit_match_reasoning'], result['missing_skills'], current_hash)

    return result

@app.get("/search-keywords")
def get_search_keywords():
    return {"keywords": load_search_keywords()}

class KeywordsUpdate(BaseModel):
    keywords: List[str]

@app.put("/search-keywords")
def update_search_keywords(update: KeywordsUpdate):
    save_search_keywords(update.keywords)
    return {"keywords": update.keywords}

class ScanRequest(BaseModel):
    max_results_per_keyword: Optional[int] = 50

@app.post("/scan-jobs")
async def scan_jobs(request: ScanRequest = ScanRequest()):
    keywords = load_search_keywords()
    if not keywords:
        raise HTTPException(status_code=400, detail="No search keywords saved yet — add some in Settings first")

    all_mapped = []
    for source in SOURCES:
        try:
            items = await asyncio.to_thread(source.scan, keywords, request.max_results_per_keyword)
            all_mapped.extend(items)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"{source.name} scan failed: {e}")

    # Dedup runs BEFORE any DeepSeek call, deliberately: known_hashes covers both
    # postings (already tracked) and discovered_postings (already scraped in a
    # previous scan), so a duplicate is thrown away here for free instead of
    # costing a fit-scoring API call it'll never be reviewed for.
    known_hashes = get_all_known_content_hashes()
    scanned_at = datetime.now(timezone.utc).isoformat()

    new_items = []
    seen_this_scan = set()
    for mapped in all_mapped:
        content_hash = compute_content_hash(mapped["title"], mapped["company"], mapped["url"])
        if content_hash in known_hashes or content_hash in seen_this_scan:
            continue
        seen_this_scan.add(content_hash)
        mapped["content_hash"] = content_hash
        mapped["scanned_at"] = scanned_at
        new_items.append(mapped)

    for item in new_items:
        insert_discovered_posting(**item)

    resume_data = load_resume_data()
    resume_hash = get_resume_data_hash()

    async def triage(item):
        cached = get_fit_cache(item["content_hash"])
        if cached and cached['resume_hash'] == resume_hash:
            return
        result = await asyncio.to_thread(
            quick_fit_check, resume_data, item["title"], item["company"], item["description"]
        )
        save_fit_cache(item["content_hash"], result['fit_match_score'], result['fit_match_reasoning'], result['missing_skills'], resume_hash)

    await asyncio.gather(*(triage(item) for item in new_items))

    return {
        "scanned": len(all_mapped),
        "new": len(new_items),
        "skipped_duplicates": len(all_mapped) - len(new_items),
        "keywords_used": keywords
    }

@app.get("/discovered-postings")
def list_discovered():
    return list_discovered_postings_with_fit()

class DiscoveredIdsRequest(BaseModel):
    ids: List[int]

@app.post("/discovered-postings/approve")
def approve_discovered(request: DiscoveredIdsRequest):
    return approve_discovered_postings(request.ids)

@app.post("/discovered-postings/dismiss")
def dismiss_discovered(request: DiscoveredIdsRequest):
    dismiss_discovered_postings(request.ids)
    return {"dismissed": request.ids}

# In-memory only, per the lightweight scope of this feature — conversations
# reset on server restart and aren't meant to survive a page reload either.
_dashboard_chat_history = []
_posting_chat_histories = {}  # posting_id -> history list

class ChatRequest(BaseModel):
    message: str

@app.post("/chat")
async def chat_endpoint(request: ChatRequest):
    reply = await asyncio.to_thread(run_dashboard_chat, _dashboard_chat_history, request.message)
    return {"reply": reply}

@app.post("/chat/{posting_id}")
async def posting_chat_endpoint(posting_id: int, request: ChatRequest):
    posting = get_posting_with_fit(posting_id)
    if not posting:
        raise HTTPException(status_code=404, detail="Posting not found")

    if not posting.get("tailored_resume_json"):
        return {"reply": "There's no tailored resume for this posting yet — generate one first with the \"Generate / Refresh Tailored Resume\" button above, and I can help explain it once it's ready."}

    tailored = json.loads(posting["tailored_resume_json"])
    history = _posting_chat_histories.setdefault(posting_id, [])
    reply = await asyncio.to_thread(run_posting_chat, history, request.message, posting, tailored)
    return {"reply": reply}

# app.mount ->"mount" means attaching a whole mini-application (in this case, a static file server) onto a specific URL path of your main app, rather than defining one route at a time like you've done with @app.get(...)
app.mount("/dashboard", StaticFiles(directory="static", html=True), name="dashboard")   # sets up a /dashboard URL on your server that directly serves the files sitting in your static folder, so visiting http://localhost:8000/dashboard/dashboard.html shows your dashboard.html page as-is.
