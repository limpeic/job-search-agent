import json
import os

KEYWORDS_PATH = "search_keywords.json"


def load_search_keywords():
    if not os.path.exists(KEYWORDS_PATH):
        return []
    with open(KEYWORDS_PATH, "r") as f:
        return json.load(f)


def save_search_keywords(keywords):
    with open(KEYWORDS_PATH, "w") as f:
        json.dump(keywords, f, indent=2)
