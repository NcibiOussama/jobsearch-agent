"""The candidate's search settings, chosen on the board's Settings page and saved in MongoDB.

`python3 tools/db.py pull` (or `db.py settings`) writes them to tools/settings.json; every tool reads
them from there through this module. Without the file (or offline), the defaults below apply.
"""
import json
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
FILE = HERE / "settings.json"

# Keep in sync with src/lib/settings.ts (DEFAULT_SETTINGS).
DEFAULTS = {
    "regions": {"europe": True, "gulf": True, "world": True, "remote": True, "tunisia": True},
    "tools": {
        "companyBoards": True,   # tools/ats_scan.py scan (tools/companies.txt)
        "openjobs": True,        # + the companies imported from OpenJobs (tools/companies_openjobs.txt)
        "jobspy": True,          # tools/jobspy_search.py (LinkedIn, Indeed, Bayt)
        "jobspipe": True,        # tools/jobspipe_search.py (JobsPipe, visa-sponsoring roles, paid credits)
        "sitesScan": True,       # tools/sites_scan.py (the sites in data/sites.json)
        "hackerNews": True,      # tools/ats_scan.py hn
        "webSearch": True,       # web searches by the routine (Indeed, Welcome to the Jungle, ...)
        "discord": True,         # the routine's message after each run
    },
    "sites": {},                 # site name -> False when switched off (missing = on)
    "search": {
        "minMatch": "Good",      # "Strong" or "Good"
        "othersStrongOnly": True,  # Gulf, world and remote: Strong only (Europe and Tunisia first)
        "maxNewPerRun": 6,
        "freshHours": 72,        # how recent JobSpy / JobsPipe results must be
        "jobspipeCreditsPerRun": 15,
    },
    "trashDays": 7,
}


def load():
    try:
        raw = json.loads(FILE.read_text(encoding="utf-8"))
    except Exception:
        raw = {}
    out = json.loads(json.dumps(DEFAULTS))
    for key, value in raw.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key].update(value)
        elif key in out:
            out[key] = value
    return out


S = load()


def tool_on(name):
    return bool(S["tools"].get(name, True))


def site_on(name):
    return S["sites"].get(name, True) is not False


def region_on(region):
    return bool(S["regions"].get(region, True))


def search(key):
    return S["search"].get(key, DEFAULTS["search"].get(key))
