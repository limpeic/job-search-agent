import sqlite3
import json
from datetime import datetime, timezone

DB_PATH = "job_agent.db" # SQLite will create this file automatically the first time you connect to it. 

def get_connection():
    conn = sqlite3.connect(DB_PATH) # opens (or creates) that file and gives u a 'conn' object to talk to it.
    conn.row_factory = sqlite3.Row  # lets us access columns by name, not just index
    return conn 

def init_db():
    conn = get_connection()
    # conn.execute --> "take this string and send it to the database to run", 
    # inside is one long string, written in SQL,  the language databases specifically understand, not Python
    # Python doesn't understand CREATE TABLE, it just passes that text along to SQLite, which does understand it.
    conn.execute(""" 
        CREATE TABLE IF NOT EXISTS postings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT,
            company TEXT,
            description TEXT,
            salary TEXT,
            location TEXT,
            url TEXT,
            content_hash TEXT UNIQUE,
            status TEXT DEFAULT 'saved',
            tags TEXT DEFAULT '',
            tailored_resume TEXT,
            imported_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fit_cache (
            content_hash TEXT PRIMARY KEY,
            fit_score INTEGER,
            fit_reasoning TEXT,
            fit_missing_skills TEXT,
            resume_hash TEXT
        )
    """)
    # Scraped-but-not-yet-reviewed postings. Deliberately separate from
    # `postings` so nothing here can appear in the main dashboard, tags,
    # stats, or sheet sync until explicitly approved (moved into `postings`).
    conn.execute("""
        CREATE TABLE IF NOT EXISTS discovered_postings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT,
            company TEXT,
            description TEXT,
            salary TEXT,
            location TEXT,
            url TEXT,
            content_hash TEXT UNIQUE,
            posted_date TEXT,
            scanned_at TEXT
        )
    """)
    # Content hashes that were intentionally removed (a posting deleted, or a
    # discovered posting dismissed). Once a row is gone from both `postings`
    # and `discovered_postings`, its hash disappears from those tables too —
    # without this, the next scan has no memory that it was rejected on
    # purpose and re-inserts it as if it were new.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS dismissed_hashes (
            content_hash TEXT PRIMARY KEY,
            reason TEXT,
            dismissed_at TEXT
        )
    """)
    # Add caching columns if they don't already exist
    existing_columns = [row[1] for row in conn.execute("PRAGMA table_info(postings)").fetchall()] # PRAGMA table_info(postings) ->  check each new column against that list, and only add it if it's missing.

    new_columns = {
        "fit_score": "INTEGER",
        "fit_reasoning": "TEXT",
        "fit_missing_skills": "TEXT",
        "fit_resume_hash": "TEXT",
        "tailored_resume_json": "TEXT",
        "tailored_resume_hash": "TEXT",
        "date_applied": "TEXT",
        "interview_date": "TEXT",
        "notes": "TEXT",
        "resume_file_path": "TEXT",
        "required_skills": "TEXT",
        "required_skills_prompt_hash": "TEXT"
    }

    for col_name, col_type in new_columns.items():
        if col_name not in existing_columns:
            conn.execute(f"ALTER TABLE postings ADD COLUMN {col_name} {col_type}")


    conn.commit()
    conn.close()


# /quick-fit receives a posting
#    → hash it
#    → get_fit_cache(hash) — anything saved?
#        → yes, and resume hash matches → return saved result, skip DeepSeek entirely
 #       → no, or resume changed → call DeepSeek → save_fit_cache(...) the new result → return it


# the read side. Given a posting's content hash, it looks up whether you've already checked fit on this exact posting before.
# Returns the saved result (score, reasoning, missing skills, and the resume hash it was calculated against) if found, or None if this posting has never been checked.
# This is what /quick-fit will call first, before deciding whether to bother calling DeepSeek at all.
def get_fit_cache(content_hash):
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM fit_cache WHERE content_hash = ?", (content_hash,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None

# the write side. After DeepSeek actually runs a fresh fit-check, this stores the result, so next time get_fit_cache is called with the same hash, it finds something. 
# ON CONFLICT(content_hash) DO UPDATE SET ->  "if a row with this hash already exists, don't error — just update its other columns instead. (other columns -> columns other than the content_hash, so fit_score, fit_reasoning, fit_missing_skills, resume_hash)
# content_hash -> the identifier for which specific job posting
def save_fit_cache(content_hash, fit_score, fit_reasoning, missing_skills, resume_hash):
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO fit_cache (content_hash, fit_score, fit_reasoning, fit_missing_skills, resume_hash)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(content_hash) DO UPDATE SET
            fit_score = excluded.fit_score,
            fit_reasoning = excluded.fit_reasoning,
            fit_missing_skills = excluded.fit_missing_skills,
            resume_hash = excluded.resume_hash
        """,
        (content_hash, fit_score, fit_reasoning, json.dumps(missing_skills), resume_hash)
    )
    conn.commit()
    conn.close()



def get_posting_by_id(posting_id: int):
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM postings WHERE id = ?", (posting_id,) #finds exactly one row by its unique ID
    ).fetchone()
    conn.close()
    return dict(row) if row else None # converts it to a usable dictionary, or returns None cleanly if no posting has that ID


# Returns the deleted row (as a dict) so callers can clean up whatever it
# referenced (resume file, synced Sheet row) without a separate lookup —
# or None if there was nothing to delete.
def delete_posting(posting_id: int):
    conn = get_connection()
    row = conn.execute("SELECT * FROM postings WHERE id = ?", (posting_id,)).fetchone()
    if not row:
        conn.close()
        return None
    conn.execute("DELETE FROM postings WHERE id = ?", (posting_id,))
    _record_dismissed_hash(conn, row["content_hash"], "deleted_posting")
    conn.commit()
    conn.close()
    return dict(row)


def _record_dismissed_hash(conn, content_hash, reason):
    conn.execute(
        "INSERT OR IGNORE INTO dismissed_hashes (content_hash, reason, dismissed_at) VALUES (?, ?, ?)",
        (content_hash, reason, datetime.now(timezone.utc).isoformat())
    )

# json used to store the missing_skills list and full tailored result as text in the database, since SQLite columns are flat, not nested structures.
def save_fit_result(posting_id, fit_score, fit_reasoning, missing_skills, resume_hash):
    conn = get_connection()
    conn.execute(
        """
        UPDATE postings
        SET fit_score = ?, fit_reasoning = ?, fit_missing_skills = ?, fit_resume_hash = ?
        WHERE id = ?
        """,
        (fit_score, fit_reasoning, json.dumps(missing_skills), resume_hash, posting_id)
    )
    conn.commit()
    conn.close()


def save_tailored_result(posting_id, tailored_json, resume_hash):
    conn = get_connection()
    conn.execute(
        """
        UPDATE postings
        SET tailored_resume_json = ?, tailored_resume_hash = ?
        WHERE id = ?
        """,
        (json.dumps(tailored_json), resume_hash, posting_id)
    )
    conn.commit()
    conn.close()


# fit_cache (not the postings.fit_* columns) is the source of truth for fit data,
# so list/detail reads join against it rather than trusting whatever's on the row.
def _merge_fit_cache_row(row):
    d = dict(row)
    if d["cache_fit_score"] is not None:
        d["fit_score"] = d["cache_fit_score"]
        d["fit_reasoning"] = d["cache_fit_reasoning"]
        d["fit_missing_skills"] = d["cache_fit_missing_skills"]
    del d["cache_fit_score"], d["cache_fit_reasoning"], d["cache_fit_missing_skills"]
    return d


_POSTINGS_WITH_FIT_QUERY = """
    SELECT p.*,
           fc.fit_score AS cache_fit_score,
           fc.fit_reasoning AS cache_fit_reasoning,
           fc.fit_missing_skills AS cache_fit_missing_skills
    FROM postings p
    LEFT JOIN fit_cache fc ON p.content_hash = fc.content_hash
"""


def list_postings_with_fit():
    conn = get_connection()
    rows = conn.execute(_POSTINGS_WITH_FIT_QUERY + " ORDER BY p.id DESC").fetchall()
    conn.close()
    return [_merge_fit_cache_row(row) for row in rows]


def get_posting_with_fit(posting_id):
    conn = get_connection()
    row = conn.execute(_POSTINGS_WITH_FIT_QUERY + " WHERE p.id = ?", (posting_id,)).fetchone()
    conn.close()
    return _merge_fit_cache_row(row) if row else None


# Whitelisted so this stays safe to build a dynamic SET clause from, even though
# callers today are all internal (main.py), not raw request keys.
ALLOWED_UPDATE_FIELDS = {
    "tags", "status", "date_applied", "interview_date", "notes",
    "resume_file_path", "required_skills", "required_skills_prompt_hash"
}


def update_posting_fields(posting_id, **fields):
    fields = {k: v for k, v in fields.items() if k in ALLOWED_UPDATE_FIELDS}
    if "tags" in fields and isinstance(fields["tags"], list):
        fields["tags"] = ",".join(sorted({t.strip() for t in fields["tags"] if t.strip()}))
    if not fields:
        return

    set_clause = ", ".join(f"{col} = ?" for col in fields)
    values = list(fields.values()) + [posting_id]

    conn = get_connection()
    conn.execute(f"UPDATE postings SET {set_clause} WHERE id = ?", values)
    conn.commit()
    conn.close()


def get_all_tags():
    conn = get_connection()
    rows = conn.execute("SELECT tags FROM postings WHERE tags IS NOT NULL AND tags != ''").fetchall()
    conn.close()
    tag_set = set()
    for row in rows:
        tag_set.update(t.strip() for t in row["tags"].split(",") if t.strip())
    return sorted(tag_set)


def get_tag_stats():
    conn = get_connection()
    rows = conn.execute("SELECT tags, status FROM postings").fetchall()
    conn.close()

    statuses = ["saved", "applied", "interview", "rejected"]
    stats = {}
    for row in rows:
        tags = [t.strip() for t in (row["tags"] or "").split(",") if t.strip()]
        status = row["status"] or "saved"
        for tag in tags:
            stats.setdefault(tag, {s: 0 for s in statuses})
            if status in stats[tag]:
                stats[tag][status] += 1

    return [{"tag": tag, **counts} for tag, counts in sorted(stats.items())]


def save_required_skills(posting_id, skills, prompt_hash):
    conn = get_connection()
    conn.execute(
        "UPDATE postings SET required_skills = ?, required_skills_prompt_hash = ? WHERE id = ?",
        (json.dumps(skills), prompt_hash, posting_id)
    )
    conn.commit()
    conn.close()


def get_all_known_content_hashes():
    """Union of content_hash across postings, discovered_postings, and
    dismissed_hashes — the dedup check a scan runs against before inserting
    anything new. dismissed_hashes is what keeps a deleted/dismissed posting
    from resurfacing once its row is gone from the other two tables."""
    conn = get_connection()
    postings_hashes = {r["content_hash"] for r in conn.execute("SELECT content_hash FROM postings").fetchall()}
    discovered_hashes = {r["content_hash"] for r in conn.execute("SELECT content_hash FROM discovered_postings").fetchall()}
    dismissed_hashes = {r["content_hash"] for r in conn.execute("SELECT content_hash FROM dismissed_hashes").fetchall()}
    conn.close()
    return postings_hashes | discovered_hashes | dismissed_hashes


def insert_discovered_posting(title, company, description, salary, location, url, content_hash, posted_date, scanned_at):
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO discovered_postings
            (title, company, description, salary, location, url, content_hash, posted_date, scanned_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (title, company, description, salary, location, url, content_hash, posted_date, scanned_at)
    )
    conn.commit()
    conn.close()


_DISCOVERED_WITH_FIT_QUERY = """
    SELECT d.*,
           fc.fit_score AS fit_score,
           fc.fit_reasoning AS fit_reasoning,
           fc.fit_missing_skills AS fit_missing_skills
    FROM discovered_postings d
    LEFT JOIN fit_cache fc ON d.content_hash = fc.content_hash
"""


def list_discovered_postings_with_fit():
    conn = get_connection()
    rows = conn.execute(_DISCOVERED_WITH_FIT_QUERY + " ORDER BY d.id DESC").fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_discovered_posting_by_id(discovered_id):
    conn = get_connection()
    row = conn.execute(_DISCOVERED_WITH_FIT_QUERY + " WHERE d.id = ?", (discovered_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def approve_discovered_postings(ids):
    """Moves discovered rows into postings (carrying scanned_at as imported_at).
    Skips (doesn't crash) if a row was separately imported via the extension
    in the meantime — content_hash is UNIQUE on postings."""
    conn = get_connection()
    approved, skipped = [], []
    for did in ids:
        row = conn.execute("SELECT * FROM discovered_postings WHERE id = ?", (did,)).fetchone()
        if not row:
            continue
        try:
            conn.execute(
                """
                INSERT INTO postings (title, company, description, salary, location, url, content_hash, imported_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (row["title"], row["company"], row["description"], row["salary"],
                 row["location"], row["url"], row["content_hash"], row["scanned_at"])
            )
            approved.append(did)
        except sqlite3.IntegrityError:
            skipped.append(did)
        conn.execute("DELETE FROM discovered_postings WHERE id = ?", (did,))
    conn.commit()
    conn.close()
    return {"approved": approved, "skipped": skipped}


def dismiss_discovered_postings(ids):
    if not ids:
        return
    conn = get_connection()
    placeholders = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT content_hash FROM discovered_postings WHERE id IN ({placeholders})", ids
    ).fetchall()
    for row in rows:
        _record_dismissed_hash(conn, row["content_hash"], "dismissed_discovered")
    conn.executemany("DELETE FROM discovered_postings WHERE id = ?", [(did,) for did in ids])
    conn.commit()
    conn.close()