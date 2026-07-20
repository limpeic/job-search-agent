import os
import requests
from dotenv import load_dotenv
from .base import JobSource

load_dotenv()


class JobsDBSource(JobSource):
    """Apify's blackfalcondata/jobsdb-scraper actor. Its `query` field is a
    single string only — no array/OR support despite what the actor's docs
    once implied (confirmed directly with the actor's maker) — so fetch()
    covers exactly one keyword; JobSource.scan() handles looping over all
    of them, concurrency, and merging."""

    name = "jobsdb"

    ACTOR_ID = "blackfalcondata/jobsdb-scraper"
    RUN_TIMEOUT_SECONDS = 300  # Apify's run-sync-get-dataset-items hard ceiling; returns 408 past this

    def __init__(self):
        self.api_token = os.getenv("APIFY_API_TOKEN")

    def fetch(self, keyword, max_results):
        actor_path = self.ACTOR_ID.replace("/", "~")
        run_url = f"https://api.apify.com/v2/acts/{actor_path}/run-sync-get-dataset-items"

        payload = {
            "query": keyword,
            "country": "HK",
            "maxResults": max_results,
            "includeDetails": True,
            "descriptionFormat": "text",
            "includeApplicantInsights": False,
        }

        response = requests.post(
            run_url,
            params={"token": self.api_token, "timeout": self.RUN_TIMEOUT_SECONDS},
            json=payload,
            timeout=self.RUN_TIMEOUT_SECONDS + 20
        )

        if response.status_code == 408:
            raise RuntimeError(f"Apify scan for '{keyword}' exceeded the 300s run limit")
        response.raise_for_status()

        return response.json()

    def map(self, raw_item):
        return {
            "title": raw_item.get("title"),
            "company": raw_item.get("company"),
            "location": raw_item.get("location"),
            "salary": raw_item.get("salaryText"),
            "description": raw_item.get("description"),
            "url": raw_item.get("canonicalUrl"),
            "posted_date": raw_item.get("postedDate"),
        }
