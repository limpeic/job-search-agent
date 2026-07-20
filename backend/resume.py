import json
import hashlib


def load_resume_data():
    with open("resume_data.json", "r") as f:
        return json.load(f)

#  converts your whole resume JSON into a single consistent string (sort_keys=True ensures the same data always produces the same string,
#  regardless of key order), then hashes it — same technique as your posting dedup. If you edit anything in resume_data.json, this hash changes.
def get_resume_data_hash():
    data = load_resume_data()
    data_string = json.dumps(data, sort_keys=True)
    return hashlib.sha256(data_string.encode()).hexdigest()