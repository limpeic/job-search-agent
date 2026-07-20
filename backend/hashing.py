import hashlib

# Single source of truth for the dedup formula (title+company+url), so the
# extension-import path, /quick-fit, and the Apify discovery path can never
# drift into computing different hashes for the same real posting.
def compute_content_hash(title, company, url):
    raw = f"{title}|{company}|{url}"
    return hashlib.sha256(raw.encode()).hexdigest()
