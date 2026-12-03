"""Rare roles from JobsPipe (api.jobspipe.dev): jobs that OFFER visa sponsorship, mid-level, his stack.

JobsPipe gathers LinkedIn, Indeed, Workday, Greenhouse, Bayt, EURES, Welcome to the Jungle and more,
and tags each job with visa sponsorship, seniority and employer type. The free plan has 1,000
credits ONCE (1 credit = 1 job returned, never refilled; a job already paid this month is free
again), so every run spends at most the budget set in Settings (default 15).

usage:
  JOBSPIPE_KEY=... python3 tools/jobspipe_search.py          search (respects Settings: on/off, regions, budget, freshness)
  JOBSPIPE_KEY=... python3 tools/jobspipe_search.py credits  credits left (free call)

It also writes tools/tool_status.json (credits left), which `db.py push` saves with the run log
so the board's Sources page can show it.
"""
import datetime as dt
import json
import math
import os
import pathlib
import sys
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import settings  # noqa: E402
import candidate  # noqa: E402
from ats_scan import SEEN, TITLE_BAD, board_urls, mark_seen, retrying, signals, title_fit  # noqa: E402

API = "https://api.jobspipe.dev/v1"
STATUS = HERE / "tool_status.json"
COUNTRIES = {
    "europe": ["GB", "IE", "NL", "DE", "FR", "BE", "LU", "ES", "PT", "IT", "AT", "CH", "SE", "DK", "NO", "FI", "PL", "CZ", "EE", "LT", "LV"],
    "gulf": ["AE", "SA", "QA", "KW", "BH", "OM"],
    "world": ["CA", "AU", "NZ", "SG", "JP", "HK", "MY", "KR", "US"],
}
TITLES = candidate.KW["jobspipeTitles"]
# Sent to JobsPipe (it matches parts of words, so "intern" also excluded "Internal Tools" and "rust" "Trust & Safety":
# only phrases that cannot hide inside another word). ats_scan.TITLE_BAD filters the rest on whole words.
NOT_TITLES = ["senior", "sr.", "staff engineer", "staff software", "tech lead", "team lead", "lead engineer", "lead developer",
              "lead software", "principal", "head of", "director", "manager", "architect", "internship", "junior", "graduate",
              "data scien", "machine learning", "qa engineer", "test engineer", "in test", "devrel", "sales",
              "solutions engineer", "forward deployed"] + candidate.KW["jobspipeAvoid"]


_KEY = []


def board_key():
    """The user's own JobsPipe key, saved on the board during onboarding (needs ROBOT_KEY)."""
    if not _KEY:
        try:
            from db import call as board  # noqa: E402
            _KEY.append(board("GET", "/secrets").get("jobspipeKey") or "")
        except BaseException:
            _KEY.append("")
    return _KEY[0]


def call(path, body=None):
    key = os.environ.get("JOBSPIPE_KEY", "") or board_key()
    if not key:
        sys.exit("No JobsPipe key: none in JOBSPIPE_KEY and none saved on the board (onboarding).")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method="POST" if body is not None else "GET",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "job-search-robot"})

    def once():
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    return retrying(once, waits=(5, 20))


def credits():
    a = call("/account")
    left = a.get("credits_remaining")
    STATUS.write_text(json.dumps({"jobspipe": {"creditsLeft": left, "plan": a.get("plan"), "checked": dt.datetime.now(dt.timezone.utc).isoformat()}}) + "\n", encoding="utf-8")
    return left


def main():
    if not settings.tool_on("jobspipe"):
        print("JobsPipe is switched off in Settings.")
        return
    left = credits()
    budget = int(settings.search("jobspipeCreditsPerRun") or 15)
    if not left or left <= 0:
        print("JobsPipe: no credits left. Switch it off in Settings or buy credits.")
        return
    limit = max(1, min(budget, left, 25))  # free plan: at most 25 per request
    # Paid credits go to his priority: Europe (Tunisia needs no visa, so JobsPipe adds nothing there). The Gulf and
    # world only take Strong matches, so they are searched here only when Europe is switched off.
    if settings.region_on("europe"):
        countries = list(COUNTRIES["europe"])
    else:
        countries = [c for region, codes in COUNTRIES.items() if settings.region_on(region) for c in codes]
    if not countries:
        print("JobsPipe: every region with visa needs is switched off.")
        return
    days = max(1, math.ceil(int(settings.search("freshHours") or 72) / 24))
    body = {
        "job_title_or": TITLES, "job_title_not": NOT_TITLES,
        "visa_sponsorship_or": ["offers"], "employer_type_or": ["employer"],
        "job_seniority_or": ["mid_level"], "include_unlabeled_seniority": True,
        "employment_type_or": ["full-time"], "include_unlabeled_employment_type": True,
        "job_country_code_or": countries, "posted_at_max_age_days": days,
        "max_ghost_score": 60, "limit": limit,
    }
    d = call("/jobs/search", body)
    meta, jobs = d.get("metadata", {}), d.get("data", [])
    try:
        seen = json.loads(SEEN.read_text(encoding="utf-8"))
    except Exception:
        seen = {}
    left_after = credits()
    print(f"JobsPipe: {len(jobs)} roles (posted in the last {days} days, visa sponsorship offered, mid-level, {len(countries)} countries); "
          f"{meta.get('credits_charged', 0)} credits spent, {meta.get('jobs_already_paid', 0)} were free (already paid this month); {left_after} credits left.")
    board = board_urls()
    shown = [j for j in jobs if not TITLE_BAD.search(j.get("job_title") or "")
             and (j.get("final_url") or j.get("url") or j.get("source_url") or "") not in board]
    if len(shown) < len(jobs):
        print(f"{len(jobs) - len(shown)} left out: title not for him (senior, Java, Rust...) or already on the board or in skip.")
    print("Columns: flags | fit (0-3) | country | company | title | location | posted | pay | signals | url.  JobsPipe already filtered visa = offers: confirm on the posting.")
    for j in sorted(shown, key=lambda x: (-title_fit(x.get("job_title") or ""), x.get("date_posted") or ""), reverse=False):
        url = j.get("final_url") or j.get("url") or j.get("source_url") or ""
        posted = str(j.get("date_reposted") or j.get("date_posted") or "")[:10]
        age = (dt.date.today() - dt.date.fromisoformat(posted)).days if posted else 99
        flags = " ".join(x for x in ("NEW" if url not in seen else "", "FRESH" if age <= 3 else "", "REMOTE" if j.get("remote") else "") if x) or "-"
        pay = j.get("salary_string") or ""
        sig = ["Visa sponsorship (JobsPipe)"] + [s for s in signals(j.get("description") or "") if "Visa" not in s]
        if j.get("applicant_count") is not None:
            sig.append(f"{j['applicant_count']} applicants")
        print(f"{flags} | fit {title_fit(j.get('job_title') or '')} | {j.get('country_code', '')} | {j.get('company', '')} | {j.get('job_title', '')} | {j.get('short_location', '')} | {posted} | {pay or '-'} | {', '.join(sig)} | {url}")
    mark_seen((j.get("final_url") or j.get("url") or j.get("source_url") or "") for j in shown)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if sys.argv[1:] == ["credits"]:
        print("JobsPipe credits left:", credits())
    elif len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        sys.exit(__doc__)
    else:
        main()
