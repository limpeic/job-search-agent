"""
Registry of job-discovery sources. /scan-jobs (main.py) loops over SOURCES
generically, calling source.scan(keywords, max_results_per_keyword) on each —
it never needs platform-specific code.

To add a new platform (Indeed, LinkedIn, etc.):
  1. Implement sources/<name>.py: a class(JobSource) with fetch() and map()
     (see base.py for the interface each source implements).
  2. Import it below and add an instance to SOURCES.
No other code needs to change.
"""
from .jobsdb import JobsDBSource

SOURCES = [
    JobsDBSource(),
    # Future sources go here, e.g. IndeedSource(), LinkedInSource().
]
