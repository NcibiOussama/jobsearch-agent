"""LinkedIn, Indeed and Bayt searches through JobSpy (github.com/speedyapply/JobSpy).

JobSpy reads the sites' public job search without any login. The candidate approved
using it (2026-11-24) for the daily routine only, at a low rate.

usage:
  pip install -q python-jobspy
  python3 tools/jobspy_search.py [regions] [hours]
    regions: comma list of europe,gulf,world,remote,tunisia, or "auto" (default):
             every region switched on in Settings (one search a day covers them all).
    hours:   only jobs posted in the last N hours (default 72).

Keywords cover his whole stack from SKILLS.md in ONE boolean query per location
(LinkedIn and Indeed both accept OR), so nothing is missed and LinkedIn gets few
requests. Prints roles whose title fits, freshest first, with posting date, pay,
remote flag, SIGNALS from the description, and NEW for roles not in tools/seen.json.
"""
import datetime as dt
import json
import logging
import math
import os
import pathlib
import re
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from ats_scan import TITLE_BAD, TITLE_OK, SEEN, board_urls, mark_seen, signals, title_fit  # noqa: E402
import settings  # noqa: E402

import candidate  # noqa: E402

# Every language, framework and role the candidate can be hired for (Profile > Keywords > search terms).
STACK = candidate.or_query(candidate.KW["searchTerms"])
EN = candidate.query(candidate.KW["searchTerms"], candidate.KW["roleWords"])
FR = candidate.query(candidate.KW["frTerms"] or candidate.KW["searchTerms"], candidate.KW["frRoleWords"])
VISA = EN + ' ("visa sponsorship" OR relocation)'

# (region, place, Indeed country or None, terms). Searched in this order: Tunisia and Europe first (his priority, and
# LinkedIn refuses the later searches: it lets about 13 through), then remote, Gulf and world (Strong matches only).
# Tunisia goes first: only 2 searches, and LinkedIn is the main source of good Tunisian jobs.
LOCATIONS = [
    ("tunisia", "Tunisia", None, [EN, FR]),
    ("europe", "United Kingdom", "uk", [EN]),
    ("europe", "Netherlands", "netherlands", [EN]),
    ("europe", "Germany", "germany", [EN]),
    ("europe", "Ireland", "ireland", [EN]),
    ("europe", "Spain", "spain", [EN]),
    ("europe", "Portugal", "portugal", [EN]),
    ("europe", "France", "france", [EN, FR]),
    ("europe", "Belgium", "belgium", [EN, FR]),
    ("europe", "Switzerland", "switzerland", [EN]),
    ("europe", "Sweden", "sweden", [EN]),
    ("europe", "Poland", "poland", [VISA]),
    ("europe", "European Union", None, [VISA]),
    ("remote", "EMEA", None, [EN]),
    ("remote", "Worldwide", None, [EN]),
    ("gulf", "United Arab Emirates", "united arab emirates", [EN]),
    ("gulf", "Saudi Arabia", "saudi arabia", [EN]),
    ("gulf", "Qatar", "qatar", [EN]),
    ("gulf", "Kuwait", "kuwait", [EN]),
    ("gulf", "Bahrain", "bahrain", [EN]),
    ("gulf", "Oman", "oman", [EN]),
    ("world", "Canada", "canada", [VISA]),
    ("world", "Australia", "australia", [VISA]),
    ("world", "New Zealand", "new zealand", [VISA]),
    ("world", "Singapore", "singapore", [EN]),
    ("world", "Japan", "japan", [VISA]),
    ("world", "Hong Kong", "hong kong", [EN]),
    ("world", "Malaysia", "malaysia", [VISA]),
    ("world", "United States", "usa", [VISA]),
]
# LinkedIn answers 429 to bursts from cloud machines (25 of ~35 searches refused at an 8 s gap): space the
# searches out. JobSpy runs in the background, so a slower pass costs nothing.
LINKEDIN_GAP = 25          # seconds between LinkedIn searches
LINKEDIN_RETRY_GAP = 45    # seconds between the refused ones on the retry pass
EXTRA_BAD = re.compile(r"\b(stage|stagiaire|alternance|alternant|apprenti|pfe|freelance|contract|contractor|internship|robotics|embedded|field application|sap|wordpress|shopify|salesforce|odoo)\b", re.I)
GULF = re.compile(r"emirates|uae|dubai|abu dhabi|sharjah|ajman|saudi|riyadh|jeddah|dammam|khobar|qatar|doha|kuwait|bahrain|manama|oman|muscat", re.I)
AGENCY = re.compile(r"talentmate|jobgether|edari|qrusible|hirealpha|michael page|hays\b|robert walters|randstad|adecco|manpower|kforce|confidential|recruit|staffing|headhunt|talent (solutions|acquisition)|outsourc|crossover|toptal|turing\.com|braintrust|lemon\.io", re.I)


class Blocked(logging.Handler):
    """Notices JobSpy's "429 (blocked)" log lines so LinkedIn is left alone for the rest of the run."""
    hit = False

    def emit(self, record):
        if "429" in record.getMessage():
            Blocked.hit = True


def num(v):
    try:
        f = float(v)
        return None if math.isnan(f) else int(f)
    except (TypeError, ValueError):
        return None


def main():
    try:
        from jobspy import scrape_jobs  # imported here so --help works without it
    except ImportError:
        # The routine's sandbox sometimes lacks it, or a quiet "pip install" failed: install it here and show why if it fails.
        import subprocess
        for extra in ([], ["--break-system-packages"], ["--user", "--break-system-packages"]):
            r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "python-jobspy", *extra], capture_output=True, text=True)
            if r.returncode == 0:
                break
        try:
            from jobspy import scrape_jobs
        except ImportError:
            print("JOBSPY NOT INSTALLED: pip said:\n" + (r.stderr or r.stdout)[-1500:])
            print("Fall back to LinkedIn's public list pages and web search (SEARCH.md step 4).")
            return
    for name in ("jobspy", "jobspy.linkedin", "jobspy.indeed", "jobspy.bayt", "JobSpy:Linkedin", "JobSpy:Indeed"):
        logging.getLogger(name).addHandler(Blocked())

    if not settings.tool_on("jobspy"):
        print("LinkedIn, Indeed and Bayt (JobSpy) are switched off in Settings.")
        return
    arg = sys.argv[1] if len(sys.argv) > 1 else "auto"
    if arg == "auto":
        arg = "europe,gulf,world,remote,tunisia"  # every region; those switched off in Settings are dropped below
    regions = [r for r in arg.split(",") if settings.region_on(r)]
    hours = int(sys.argv[2]) if len(sys.argv) > 2 else int(settings.search("freshHours") or 72)
    use = {"linkedin": settings.site_on("LinkedIn Jobs"), "indeed": settings.site_on("Indeed"),
           "bayt": settings.site_on("Bayt UAE") or settings.site_on("Bayt Saudi Arabia") or settings.site_on("Bayt")}
    try:
        seen = json.loads(SEEN.read_text(encoding="utf-8"))
    except Exception:
        seen = {}
    board = board_urls()
    # One boolean query covers his whole stack per country, so 25 results was a thin slice of a big market
    # (the UK alone lists far more than 25 matching roles in 3 days). On GitHub Actions, where waiting costs nothing,
    # JOBSPY_RESULTS=50 reads twice as deep for Europe and Tunisia (more LinkedIn pages, so more 429s to wait out).
    deep = int(os.environ.get("JOBSPY_RESULTS", "25"))
    wanted = {"europe": deep, "tunisia": deep}

    searches = []
    for region, place, country, terms in LOCATIONS:
        if region in regions:
            for term in terms:
                sites = [x for x in ["linkedin"] + (["indeed"] if country else []) if use[x]]
                if sites:
                    searches.append((region, sites, term, place, country, region == "remote"))
    if "gulf" in regions and use["bayt"]:
        searches.append(("gulf", ["bayt"], "backend developer", "", None, False))
        searches.append(("gulf", ["bayt"], "full stack developer", "", None, False))

    rows, notes = {}, []
    state = {"last_linkedin": 0.0}

    def run(search, gap):
        """One search. Returns the LinkedIn part to retry later if LinkedIn rate-limited it."""
        region, sites, term, place, country, remote = search
        label = f"{region} | {place or 'Bayt'} | {'FR' if term == FR else 'visa' if term == VISA else 'stack' if term == EN else term}"
        deferred = None
        if "linkedin" in sites and Blocked.hit:  # LinkedIn is cooling down: do the rest now, LinkedIn later
            deferred = (region, ["linkedin"], term, place, country, remote)
            sites = [x for x in sites if x != "linkedin"]
            if not sites:
                notes.append(f"{label}: LinkedIn deferred (429)")
                return deferred
        if "linkedin" in sites:  # be gentle: LinkedIn rate-limits bursts
            time.sleep(max(0.0, gap - (time.time() - state["last_linkedin"])))
            state["last_linkedin"] = time.time()
        was_blocked = Blocked.hit
        try:
            df = scrape_jobs(site_name=sites, search_term=term, location=place or None, results_wanted=wanted.get(region, 25), hours_old=hours,
                             country_indeed=country or "usa", is_remote=remote, linkedin_fetch_description=False, verbose=0)
        except Exception as e:
            notes.append(f"{label}: FAILED {str(e)[:100]}")
            return deferred
        if "linkedin" in sites and Blocked.hit and not was_blocked:
            deferred = (region, ["linkedin"], term, place, country, remote)  # this call hit the limit
        kept = 0
        for _, r in df.iterrows():
            title, company, url = str(r.get("title") or ""), str(r.get("company") or ""), str(r.get("job_url") or "")
            if not url or url in rows or url in board or not TITLE_OK.search(title) or TITLE_BAD.search(title) or EXTRA_BAD.search(title) or AGENCY.search(company):
                continue
            if region == "gulf" and not GULF.search(str(r.get("location") or "")):
                continue  # Bayt also lists India, Pakistan and Egypt
            desc = r.get("description")
            desc = desc if isinstance(desc, str) else ""
            lo, hi = num(r.get("min_amount")), num(r.get("max_amount"))
            pay = f"{r.get('currency') or ''} {lo}-{hi or lo}/{r.get('interval') or ''}".strip() if lo else ""
            rows[url] = dict(region=region, site=str(r.get("site")), title=title, company=company, loc=str(r.get("location") or ""),
                             posted=str(r.get("date_posted") or "")[:10], remote=bool(r.get("is_remote")), pay=pay,
                             signals=signals(desc) if desc else [], new=url not in seen, url=url, fit=title_fit(title))
            kept += 1
        notes.append(f"{label}: {len(df)} found, {kept} kept")
        return deferred

    pending = [d for d in (run(x, LINKEDIN_GAP) for x in searches) if d]
    # A good job can be in the search LinkedIn refused: wait for its limit to clear and try again. LinkedIn lets
    # about 13 searches through, then refuses for a while, so each retry pass gets a few more done. In the routine one
    # 5-minute wait (time costs usage there); on GitHub Actions JOBSPY_RETRY_WAITS="600,1200" (time costs nothing).
    waits = [int(w) for w in os.environ.get("JOBSPY_RETRY_WAITS", "300").split(",") if w.strip().isdigit()]
    for wait in waits:
        if not pending:
            break
        print(f"LinkedIn rate-limited {len(pending)} search(es); waiting {wait // 60} minutes and retrying...", file=sys.stderr, flush=True)
        time.sleep(wait)
        Blocked.hit = False
        pending = [d for d in (run(x, LINKEDIN_RETRY_GAP) for x in pending) if d]
    still_blocked = len(pending)

    today = dt.date.today()

    def age(r):
        try:
            return (today - dt.date.fromisoformat(r["posted"])).days
        except Exception:
            return 99

    priority = {"europe": 0, "tunisia": 0, "remote": 1, "gulf": 1, "world": 1}  # Europe and Tunisia first
    # The same job is often listed by several agencies or reposted: keep one row per company and title.
    unique = {}
    for r in sorted(rows.values(), key=lambda r: (not r["new"], age(r))):
        unique.setdefault((r["company"].lower().strip(), re.sub(r"\W+", " ", r["title"].lower()).strip()), r)
    # Only roles not judged in an earlier run are listed (freshHours spans 3 daily runs, so most rows repeat).
    old = [r for r in unique.values() if not r["new"]]
    out = sorted((r for r in unique.values() if r["new"]), key=lambda r: (priority.get(r["region"], 1), 0 if age(r) <= 3 else 1, -r["fit"], age(r), r["region"]))
    print(f"Regions {','.join(regions)}: {len(unique)} roles kept from {len(notes)} searches (posted in the last {hours} h; titles, agencies, "
          f"board and skip filtered); {len(out)} NEW listed below, {len(old)} judged in an earlier run left out.")
    if still_blocked:
        print(f"WARNING: LinkedIn still refused {still_blocked} search(es) after {sum(waits) // 60} minutes of retries (their Indeed part, where there is one, was read); "
              "cover them with the LinkedIn list pages later in the run (SEARCH.md step 4).")
    print("Searches: " + "; ".join(notes))
    print("Columns: flags | fit (0-3: his Core stack in the title) | region | site | company | title | location | posted | pay | signals | url.  "
          "Europe and Tunisia first, then FRESH, then best fit; one LinkedIn page at a time.")
    for r in out:
        flags = " ".join(x for x in ("NEW" if r["new"] else "", "FRESH" if age(r) <= 3 else "", "REMOTE" if r["remote"] else "") if x) or "-"
        print(f"{flags} | fit {r['fit']} | {r['region']} | {r['site']} | {r['company']} | {r['title']} | {r['loc']} | {r['posted'] or '?'} | {r['pay'] or '-'} | {', '.join(r['signals']) or '-'} | {r['url']}")
    mark_seen(r["url"] for r in rows.values())  # uploaded only with `db.py save --seen`, after the routine judged them


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        sys.exit(__doc__)
    main()
