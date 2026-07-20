from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed

MAX_CONCURRENT_RUNS = 5  # cap simultaneous fetches per source, regardless of keyword count


class JobSource(ABC):
    """Common interface every job-discovery source implements.

    To add a new source (e.g. Indeed, LinkedIn):
      1. Create sources/<name>.py with a class(JobSource) implementing
         fetch() and map() below.
      2. Add an instance to the SOURCES list in sources/__init__.py.

    That's the whole integration surface. /scan-jobs (main.py) loops over
    SOURCES generically and never needs to know about individual platforms —
    it just calls source.scan(keywords, max_results_per_keyword) on each one.
    The multi-keyword concurrency, merging, and within-source dedup below
    (scan()) is shared for free; a new source only ever implements the two
    methods below it.
    """

    name: str  # short identifier, e.g. "jobsdb" — used in logs/errors

    @abstractmethod
    def fetch(self, keyword: str, max_results: int) -> list:
        """Runs a single-keyword search against this source. Returns raw
        result dicts exactly as the source's own API returns them (unmapped)."""
        raise NotImplementedError

    @abstractmethod
    def map(self, raw_item: dict) -> dict:
        """Maps one raw result dict to our shared posting schema:
        {title, company, location, salary, description, url, posted_date}"""
        raise NotImplementedError

    def scan(self, keywords: list, max_results_per_keyword: int) -> list:
        """Runs fetch() across all keywords (concurrent, capped), maps every
        result, and dedupes by url — the one field every mapped item is
        guaranteed to have regardless of source. One keyword's failure is
        logged and skipped rather than sinking the whole scan."""
        raw_items = []
        with ThreadPoolExecutor(max_workers=min(len(keywords), MAX_CONCURRENT_RUNS)) as executor:
            futures = {executor.submit(self.fetch, kw, max_results_per_keyword): kw for kw in keywords}
            for future in as_completed(futures):
                keyword = futures[future]
                try:
                    raw_items.extend(future.result())
                except Exception as e:
                    print(f"{self.name} scan for keyword '{keyword}' failed: {e}")

        seen_urls = set()
        mapped_items = []
        for raw in raw_items:
            mapped = self.map(raw)
            if not mapped.get("title") or not mapped.get("url"):
                continue
            if mapped["url"] in seen_urls:
                continue
            seen_urls.add(mapped["url"])
            mapped_items.append(mapped)

        return mapped_items
