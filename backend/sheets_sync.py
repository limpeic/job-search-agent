import os
from dotenv import load_dotenv
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

load_dotenv()

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
CREDENTIALS_PATH = os.getenv("GOOGLE_SHEETS_CREDENTIALS_PATH")
SHEET_ID = os.getenv("GOOGLE_SHEET_ID")

# Tracker columns pushed to the sheet, in column order. content_hash is
# appended as the last column purely as a lookup key for matching rows on
# repeat syncs — it's not meant to be a human-facing field.
TRACKER_COLUMNS = [
    "title", "company", "location", "salary", "status",
    "date_applied", "interview_date", "notes", "url"
]
HEADER_ROW = [
    "Title", "Company", "Location", "Salary", "Status",
    "Date Applied", "Interview Date", "Notes", "URL", "Content Hash"
]


def _get_service():
    creds = Credentials.from_service_account_file(CREDENTIALS_PATH, scopes=SCOPES)
    return build("sheets", "v4", credentials=creds)


def _get_sheet_metadata(service):
    metadata = service.spreadsheets().get(spreadsheetId=SHEET_ID).execute()
    props = metadata["sheets"][0]["properties"]
    return props["sheetId"], props["title"]


def _fetch_existing_rows(service, sheet_title):
    return service.spreadsheets().values().get(
        spreadsheetId=SHEET_ID, range=f"{sheet_title}!A1:J"
    ).execute().get("values", [])


def _posting_to_row(posting):
    return [posting.get(col) or "" for col in TRACKER_COLUMNS] + [posting["content_hash"]]


def get_sheet_url():
    return f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit"


def sync_tracker_to_sheet(postings):
    """Push tracker fields for all postings to the configured Google Sheet.

    Matches existing rows by content_hash (last column) so repeat syncs
    update rows in place instead of duplicating them.
    """
    service = _get_service()
    _, sheet_title = _get_sheet_metadata(service)
    existing = _fetch_existing_rows(service, sheet_title)

    # content_hash is always the last populated cell in a data row, since it's
    # never blank and it's the last column — safe to key off row[-1].
    hash_to_row = {row[-1]: i for i, row in enumerate(existing[1:], start=2) if row}

    updates = []
    if not existing:
        updates.append({"range": f"{sheet_title}!A1:J1", "values": [HEADER_ROW]})

    new_rows = []
    updated_count = 0
    for posting in postings:
        row = _posting_to_row(posting)
        row_num = hash_to_row.get(posting["content_hash"])
        if row_num:
            updates.append({"range": f"{sheet_title}!A{row_num}:J{row_num}", "values": [row]})
            updated_count += 1
        else:
            new_rows.append(row)

    if updates:
        service.spreadsheets().values().batchUpdate(
            spreadsheetId=SHEET_ID,
            body={"valueInputOption": "RAW", "data": updates}
        ).execute()

    if new_rows:
        service.spreadsheets().values().append(
            spreadsheetId=SHEET_ID,
            range=f"{sheet_title}!A1",
            valueInputOption="RAW",
            insertDataOption="INSERT_ROWS",
            body={"values": new_rows}
        ).execute()

    return {"updated": updated_count, "added": len(new_rows), "sheet_url": get_sheet_url()}


def delete_row_from_sheet(content_hash):
    """Removes the tracker row matching content_hash, if one exists.

    Returns {"deleted": False} rather than raising when the posting was
    never synced — deleting a posting that has no Sheet row yet is a no-op,
    not an error.
    """
    service = _get_service()
    sheet_id, sheet_title = _get_sheet_metadata(service)
    existing = _fetch_existing_rows(service, sheet_title)

    hash_to_row = {row[-1]: i for i, row in enumerate(existing[1:], start=2) if row}
    row_num = hash_to_row.get(content_hash)
    if not row_num:
        return {"deleted": False}

    service.spreadsheets().batchUpdate(
        spreadsheetId=SHEET_ID,
        body={"requests": [{
            "deleteDimension": {
                "range": {
                    "sheetId": sheet_id,
                    "dimension": "ROWS",
                    "startIndex": row_num - 1,  # deleteDimension is 0-indexed
                    "endIndex": row_num
                }
            }
        }]}
    ).execute()
    return {"deleted": True}
