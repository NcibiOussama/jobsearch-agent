"""Find open developer roles fast, straight from companies' own hiring systems.

Reads every company in tools/companies.txt (and tools/companies_openjobs.txt, imported
from OpenJobs, when switched on in Settings) and asks the public job APIs of Greenhouse,
Lever, Ashby, SmartRecruiters, Workable, Recruitee, Personio, Teamtailor, BambooHR,
Breezy and Join.com for its open jobs. Jobs listed there are live on the company's own careers
page, so nothing returned is a stale aggregator copy.

Each role gets its real posting date (and deadline when the system has one),
and roles never seen before are marked NEW, so fresh postings can be applied
to on their first day.

usage:
  python3 tools/ats_scan.py scan [out.json] [--all] roles to judge: NEW since the last scan, in his regions, recent (--all: not only NEW).
                                                    Boards that fail for a temporary reason are retried once, slowly, after a minute.
                                                    --ats=workable reads only those systems; --skip-ats=workable leaves them out.
  python3 tools/ats_scan.py describe <ats> <company> <job id or url>
  python3 tools/ats_scan.py questions <ats> <company> <job id or url>   the application form's questions (Greenhouse)
  python3 tools/ats_scan.py hn [days]               this month's Hacker News "Who is hiring?" posts for the stack with visa, relocation or remote
  python3 tools/ats_scan.py sponsor <company name>  is the company on the UK or Dutch official visa sponsor register?
  python3 tools/ats_scan.py alive <url> [url...]    OPEN / CLOSED / UNSURE for each posting (re-checking offers on the board)
"""
import concurrent.futures as cf
import datetime as dt
import html
import json
import os
import pathlib
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import settings  # noqa: E402  (the Settings page, through tools/settings.json)
import candidate  # noqa: E402  (the Profile page's keywords, through tools/profile/keywords.json)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
HERE = pathlib.Path(__file__).resolve().parent
SEEN = HERE / "seen.json"
TODAY = dt.date.today()

# His whole stack (cv/SKILLS.md): back end, full stack (PHP, Java, Python), DevSecOps and application security.
# Whole words only: a bare "api" also matched "therapist" and "capital".
TITLE_OK = candidate.words(candidate.KW["titleWords"], "title", tail="")
# No mobile: Flutter, native iOS/Android and React Native titles are dropped. Whole words only: the old
# substring match dropped "Internal Tools" (intern), "Trust & Safety" (rust), "Scalable" (scala), "Vector" and
# "Connector" (cto), "Headless" (head), "Latest" (test) and "Go-To-Market" (go).
TITLE_BAD = re.compile(candidate.words(candidate.GENERIC_AVOID + candidate.KW["avoidWords"], "avoid").pattern
                       + ("|" + "|".join(candidate._ok(candidate.KW["avoidRaw"], "avoidRaw")) if candidate.KW["avoidRaw"] else ""), re.I)
# Words in a posting that make it rare or urgent for a candidate who needs a visa. They are looked for in the text
# with every NO_VISA phrase removed, so "we do not offer visa sponsorship" is never read as "Visa sponsorship".
SIGNALS = [
    ("Visa sponsorship", re.compile(r"visa sponsor|sponsor(ship)? (for )?(your|a|the)? ?(work )?(visa|permit)|we (can |will |are able to )?sponsor|skilled worker visa|blue card|highly skilled migrant|kennismigrant|(help|assist|support)\w* (you )?(with |in obtaining |to obtain )?(your |the |a )?(work )?(visa|permit)", re.I)),
    ("Relocation package", re.compile(r"relocation (package|support|assistance|bonus|budget|allowance|stipend|costs?)|help(s)? (you )?(with )?(your )?relocat|relocation (is )?(provided|offered|covered|available|paid)|we (offer|provide|cover|pay for) (your )?relocation", re.I)),
    ("Salary stated", re.compile(r"(€|£|\$|eur|gbp|usd|aed|sar|chf)\s?\d{2,3}[,.]?\d{0,3}\s?(k|000)", re.I)),
    ("English-speaking team", re.compile(r"(working|company|office) language is english|english.speaking|no (german|dutch|french|japanese) (is )?(required|needed)", re.I)),
    ("Remote worldwide", re.compile(r"(remote|work from) (from )?anywhere|worldwide remote|fully remote.{0,30}(any|all) (country|countries)", re.I)),
]
NO_VISA = re.compile(
    r"\b(no|not|unable to|cannot|can't|can not|do not|don't|does not|doesn't|will not|won't)\s+(be\s+)?(able\s+to\s+)?"
    r"((offer|provide|support)\w*\s+(any\s+)?((visa|work[- ]permit|immigration)\s+)?sponsor\w*|(offer|provide)\w*\s+(any\s+)?visas?|sponsor\w*)"
    r"|not (eligible|available) for (visa |work |immigration )?sponsor\w*|sponsorship (is )?(not|un)available|\bno (visa |work permit )?sponsorship"
    r"|must (already )?(have|hold|possess) (the |a |full |an existing |existing |valid )?(legal |unrestricted )?(right|authori[sz]ation|eligibility|permission) to (live and )?work"
    r"|(must|need to|should|required to) be (legally )?(authori[sz]ed|eligible|entitled) to work"
    r"|without (the need for |requiring |needing )?(visa |current or future |employer )?sponsorship|citizens? only"
    r"|eu (work )?passport required|(eu|uk|us) citizenship (is )?required|must be (a |an )?(eu|uk|us|u\.s\.) (citizen|national)", re.I)
STACK = candidate.words(candidate.KW["stackWords"], "stack")
MOVE = re.compile(r"\bvisa\b|relocat|remote[^|]{0,40}(anywhere|worldwide|global|europe|emea|\beu\b|africa|mena)", re.I)
HN_SKIP = re.compile(r"^(location|seeking|freelancer?)\b|\bi(?:'m| am) an? (?:software|senior|full|back|front|web|mobile|experienced)|\bmy (?:resume|cv|portfolio)\b|willing to relocate|us citizens?|citizenship required|clearable|\(us\b|remote \(us|us[- ]only|us[- ]based|based in the (us|united states)|us work authori[sz]ation|position has been filled", re.I)
SENIOR = re.compile(r"\b(senior|sr\.?|staff|principal|lead|founding|intern|director|vp)\b", re.I)
LEVEL_OK = re.compile(r"\b(mid|intermediate|all levels|junior to senior|multiple (roles|positions)|various roles|software (engineers|developers)|full.?stack engineers)\b", re.I)


PERMANENT = (400, 401, 403, 404, 410)  # blocked or missing: retrying will not help (and 403 is never worked around)


class Blocked(Exception):
    """The site asked us to wait longer than is worth it (Workable once said 12 hours): give up on it now."""


def retrying(call, waits=(5, 20, 60), max_retry_after=120):
    """Run call(); on a rate limit (429), server error or timeout, wait and try again.
    A good job can sit on the source that failed, so a hiccup is never the end of it.
    A Retry-After above 5 minutes raises Blocked at once: waiting would only hold up the run."""
    last = None
    for wait in (0,) + tuple(waits):
        if wait:
            time.sleep(wait)
        try:
            return call()
        except urllib.error.HTTPError as e:
            if e.code in PERMANENT:
                raise
            last = e
            ra = (e.headers or {}).get("Retry-After", "")
            if str(ra).isdigit():
                if int(ra) > 300:
                    raise Blocked(f"HTTP {e.code}, asked to wait {int(ra) // 60} minutes") from e
                time.sleep(min(int(ra), max_retry_after))
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = e
    raise last if last else RuntimeError("no attempt made")


def get(url, data=None, headers=None, timeout=25, waits=(5, 20, 60), max_retry_after=120):
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})

    def once():
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=timeout) as r:
            return r.read()
    return retrying(once, waits, max_retry_after)


def clean(text):
    text = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(text or "")))
    return re.sub(r"\s+", " ", text).strip()


def day(value):
    """Any date-ish value (ISO text or epoch milliseconds) to YYYY-MM-DD, or ''."""
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(value / 1000, dt.timezone.utc).date().isoformat()
    m = re.match(r"\d{4}-\d{2}-\d{2}", str(value))
    return m.group(0) if m else ""


# ---------- one function per hiring system; each returns id, title, loc, url, posted, deadline ----------
def greenhouse(s):
    d = json.loads(get(f"https://boards-api.greenhouse.io/v1/boards/{s}/jobs"))
    return [dict(id=str(j["id"]), title=j["title"], loc=(j.get("location") or {}).get("name", ""), url=j["absolute_url"],
                 posted=day(j.get("first_published") or j.get("updated_at")), deadline=day(j.get("application_deadline"))) for j in d.get("jobs", [])]


def lever(s):
    d = json.loads(get(f"https://api.lever.co/v0/postings/{s}?mode=json"))
    return [dict(id=j["id"], title=j["text"], loc=f"{(j.get('categories') or {}).get('location', '')} {j.get('workplaceType') or ''}".strip(), url=j["hostedUrl"],
                 posted=day(j.get("createdAt")), deadline="") for j in d]


def ashby(s):
    d = json.loads(get(f"https://api.ashbyhq.com/posting-api/job-board/{s}"))
    return [dict(id=j["id"], title=j["title"], loc=(j.get("location") or "") + (" (remote)" if j.get("isRemote") else ""), url=j["jobUrl"],
                 posted=day(j.get("publishedAt")), deadline="") for j in d.get("jobs", [])]


def smartrecruiters(s):
    d = json.loads(get(f"https://api.smartrecruiters.com/v1/companies/{s}/postings?limit=100"))
    out = []
    for j in d.get("content", []):
        loc = j.get("location") or {}
        out.append(dict(id=j["id"], title=j["name"], loc=f"{loc.get('city', '')}, {loc.get('country', '')}{' (remote)' if loc.get('remote') else ''}",
                        url=f"https://jobs.smartrecruiters.com/{s}/{j['id']}", posted=day(j.get("releasedDate")), deadline=""))
    return out


def workable(s):
    d = json.loads(get(f"https://apply.workable.com/api/v1/widget/accounts/{s}"))
    return [dict(id=j["shortcode"], title=j["title"], loc=f"{j.get('city', '')}, {j.get('country', '')}{' (remote)' if j.get('telecommuting') else ''}", url=j["url"],
                 posted=day(j.get("published_on")), deadline="") for j in d.get("jobs", [])]


def recruitee(s):
    d = json.loads(get(f"https://{s}.recruitee.com/api/offers/"))
    return [dict(id=str(j["id"]), title=j["title"], loc=f"{j.get('city', '')}, {j.get('country', '')}{' (remote)' if j.get('remote') else ''}", url=j["careers_url"],
                 posted=day(j.get("published_at")), deadline=day(j.get("close_at"))) for j in d.get("offers", [])]


def personio(s):
    root = ET.fromstring(get(f"https://{s}.jobs.personio.de/xml?language=en", headers={"Accept": "application/xml"}))
    return [dict(id=p.findtext("id", ""), title=p.findtext("name", ""), loc=p.findtext("office", ""), url=f"https://{s}.jobs.personio.de/job/{p.findtext('id', '')}",
                 posted=day(p.findtext("createdAt", "")), deadline="") for p in root.findall("position")]


# ---------- Teamtailor, BambooHR, Breezy and Join.com ----------
# Ported from OpenJobs (github.com/outscal/OpenJobs, MIT licence) to cover the hiring systems we did not read.

def teamtailor(s):
    page = get(f"https://{s}.teamtailor.com/jobs", headers={"Accept": "text/html"}).decode("utf-8", "replace")
    out, seen = [], set()
    for m in re.finditer(r'<a\b[^>]*href="(https?://[^"]*/jobs/(\d+)[^"]*)"[^>]*>([\s\S]*?)</a>', page):
        href, jid, inner = m.group(1), m.group(2), m.group(3)
        attr = re.search(r'title="([^"]+)"', inner)
        title = clean(attr.group(1)) if attr else clean(inner)
        if jid in seen or not title:
            continue
        seen.add(jid)
        out.append(dict(id=jid, title=title, loc="", url=href, posted="", deadline=""))
    return out


def bamboohr(s):
    d = json.loads(get(f"https://{s}.bamboohr.com/careers/list"))
    rows = d.get("result") if isinstance(d, dict) else d
    out = []
    for j in rows or []:
        if str(j.get("jobOpeningStatus", "")).lower() == "closed":
            continue
        loc = j.get("location") or {}
        ats_loc = j.get("atsLocation") or {}
        place = ", ".join(x for x in (loc.get("city"), loc.get("state") or ats_loc.get("country")) if x)
        if j.get("isRemote") in (True, 1, "1"):
            place += " (remote)"
        jid = str(j.get("id", ""))
        out.append(dict(id=jid, title=j.get("jobOpeningName", ""), loc=place, url=f"https://{s}.bamboohr.com/careers/{jid}",
                        posted=day(j.get("datePosted")), deadline=""))
    return out


def breezy(s):
    rows = json.loads(get(f"https://{s}.breezy.hr/json"))
    out = []
    for p in rows if isinstance(rows, list) else []:
        loc = p.get("location") or {}
        place = loc.get("name") or ", ".join(x for x in ((loc.get("city") or {}).get("name") if isinstance(loc.get("city"), dict) else loc.get("city"),
                                                        (loc.get("country") or {}).get("name") if isinstance(loc.get("country"), dict) else loc.get("country")) if x)
        if loc.get("is_remote"):
            place += " (remote)"
        out.append(dict(id=str(p.get("friendly_id") or p.get("_id", "")), title=p.get("name", ""), loc=place,
                        url=p.get("url") or f"https://{s}.breezy.hr/p/{p.get('friendly_id', '')}", posted=day(p.get("published_date")), deadline=""))
    return out


def join(s):
    # Join.com renders with Next.js: the jobs sit in the page's __NEXT_DATA__ (jobs.items, 5 per page).
    def find_jobs(o):
        if isinstance(o, dict):
            if isinstance(o.get("jobs"), dict) and "items" in o["jobs"]:
                return o["jobs"]
            o = list(o.values())
        if isinstance(o, list):
            for v in o:
                r = find_jobs(v)
                if r:
                    return r
        return None

    out, page_no, pages = [], 1, 1
    while page_no <= min(pages, 6):
        page = get(f"https://join.com/companies/{s}?page={page_no}", headers={"Accept": "text/html"}).decode("utf-8", "replace")
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>([\s\S]*?)</script>', page)
        jobs = find_jobs(json.loads(m.group(1))) if m else None
        if not jobs:
            break
        pages = (jobs.get("pagination") or {}).get("pageCount") or 1
        for j in jobs.get("items", []):
            city = j.get("city") or {}
            place = ", ".join(x for x in (city.get("cityName"), city.get("countryName")) if x)
            if str(j.get("workplaceType", "")).upper() == "REMOTE":
                place += " (remote)"
            out.append(dict(id=str(j.get("id", "")), title=j.get("title", ""), loc=place,
                            url=f"https://join.com/companies/{s}/{j.get('idParam', j.get('id', ''))}", posted=day(j.get("createdAt")), deadline=""))
        page_no += 1
    return out


def getro(host):
    """An investor's portfolio job board on Getro (e.g. jobs.mevp.com): every job is at a funded product company and
    links to that company's own careers page. The page embeds 20 jobs per search, so it is searched per stack word."""
    out, seen = [], set()
    for term in candidate.KW["boardTerms"]:
        page = get(f"https://{host}/jobs?q={urllib.parse.quote(term)}", headers={"Accept": "text/html"}).decode("utf-8", "replace")
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>([\s\S]*?)</script>', page)
        jobs = (((json.loads(m.group(1)) if m else {}).get("props") or {}).get("pageProps") or {}).get("initialState", {}).get("jobs", {})
        for j in jobs.get("found") or []:
            if j.get("id") in seen:
                continue
            seen.add(j.get("id"))
            place = ", ".join(str(x) for x in j.get("locations") or [])
            if j.get("workMode") == "remote":
                place += " (remote)"
            out.append(dict(id=str(j.get("id")), title=j.get("title", ""), loc=place, url=j.get("url", ""),
                            posted=day((j.get("createdAt") or 0) * 1000 or None), deadline="",
                            company=(j.get("organization") or {}).get("name") or host))
        time.sleep(1)
    return out


ATS = dict(greenhouse=greenhouse, lever=lever, ashby=ashby, smartrecruiters=smartrecruiters, workable=workable, recruitee=recruitee,
           personio=personio, teamtailor=teamtailor, bamboohr=bamboohr, breezy=breezy, join=join, getro=getro)


def companies(include_imported=True, include_sponsors=True):
    """(slug, ats) from tools/companies.txt (hand-picked), tools/companies_sponsors.txt (visa sponsors found by
    tools/discover.py) and, when switched on in Settings, tools/companies_openjobs.txt.
    Every line is <slug>@<ats>; lines with an unknown system are skipped."""
    files = [HERE / "companies.txt"]
    if include_sponsors and (HERE / "companies_sponsors.txt").exists():
        files.append(HERE / "companies_sponsors.txt")
    if include_imported and settings.tool_on("openjobs") and (HERE / "companies_openjobs.txt").exists():
        files.append(HERE / "companies_openjobs.txt")
    out = []
    for f in files:
        for line in f.read_text(encoding="utf-8").splitlines():
            slug, _, ats = line.split("#", 1)[0].strip().partition("@")
            if slug and ats.strip() in ATS:
                out.append((slug, ats.strip()))
    return list(dict.fromkeys(out))


# How many boards of one hiring system are read at the same time, and the pause after each one. Workable answers
# 429 to cloud machines that read it in parallel (56 boards unread on 2026-11-26), so it is read one by one, slowly.
LIMITS = {"workable": 1}
PAUSE = {"workable": 2.0}
_sems = {}
_sems_lock = threading.Lock()


def _sem(name):
    with _sems_lock:
        if name not in _sems:
            _sems[name] = threading.Semaphore(LIMITS.get(name, 8))
        return _sems[name]


# Breaker: a hiring system that refuses 4 boards in a row (HTTP 429), or asks to wait more than 5 minutes, is
# skipped for the rest of the pass; its boards are retried in the second pass.
REFUSED = {}
REFUSED_LIMIT = 4


def scan_one(item):
    """Returns (item, jobs, None) or (item, None, why it failed)."""
    slug, ats = item
    try:
        with _sem(ats):
            if REFUSED.get(ats, 0) >= REFUSED_LIMIT:
                return item, None, "refused too many requests"
            try:
                jobs = ATS[ats](slug)
            finally:
                time.sleep(PAUSE.get(ats, 0))
    except Blocked as e:
        REFUSED[ats] = REFUSED_LIMIT
        return item, None, str(e)
    except urllib.error.HTTPError as e:
        if e.code == 429:
            REFUSED[ats] = REFUSED.get(ats, 0) + 1
        return item, None, f"HTTP {e.code}"
    except Exception as e:
        return item, None, type(e).__name__
    REFUSED[ats] = 0
    return item, jobs, None


ABANDONED = [False]  # True when a time limit left boards unread (their threads are not waited for)


def collect(items, minutes, workers=32):
    """Reads the boards; stops after `minutes` so one slow hiring system never holds up the run.
    Returns (rows with a fitting title, [(item, why) not read])."""
    rows, missing = [], []
    ex = cf.ThreadPoolExecutor(workers)
    futures = {ex.submit(scan_one, it): it for it in items}
    try:
        for fut in cf.as_completed(futures, timeout=minutes * 60):
            (slug, ats), jobs, why = fut.result()
            if why:
                missing.append(((slug, ats), why))
            for j in jobs or []:
                if TITLE_OK.search(j["title"]) and not TITLE_BAD.search(j["title"]):
                    rows.append({"company": slug, "ats": ats, **j})  # a portfolio board names each job's own company
    except cf.TimeoutError:
        missing += [(it, "time limit") for f, it in futures.items() if not f.done()]
        ABANDONED[0] = True
    ex.shutdown(wait=not ABANDONED[0], cancel_futures=True)
    return rows, missing


def age(r):
    return (TODAY - dt.date.fromisoformat(r["posted"])).days if r.get("posted") else None


def load_seen():
    try:
        return json.loads(SEEN.read_text(encoding="utf-8"))
    except Exception:
        return None


def mark_seen(urls):
    """Adds links to tools/seen.json. Re-reads the file right before writing: the scan, JobSpy, the sites and Hacker
    News run at the same time in the routine, and a copy read at the start would wipe the others' links."""
    with _seen_lock:
        seen = load_seen() or {}
        for u in urls:
            if u:
                seen.setdefault(u, TODAY.isoformat())
        cutoff = (TODAY - dt.timedelta(days=150)).isoformat()
        seen = {k: v for k, v in seen.items() if v >= cutoff}
        tmp = SEEN.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(dict(sorted(seen.items())), indent=0, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, SEEN)


_seen_lock = threading.Lock()


def save_seen(seen, rows):
    mark_seen(r["url"] for r in rows)


def board_urls():
    """Links already on the board or in skip: never listed again."""
    out = set()
    for f in ("offers.json", "skip.json"):
        try:
            out |= {x.get("url") for x in json.loads((HERE / f).read_text(encoding="utf-8")) if isinstance(x, dict)}
            out |= {x.get("applyUrl") for x in json.loads((HERE / f).read_text(encoding="utf-8")) if isinstance(x, dict) and x.get("applyUrl")}
        except Exception:
            pass
    out.discard(None)
    return out


# Where a role is, by region (only regions switched on in Settings are kept). An empty or unclear
# location is kept: Claude decides from the posting.
REGION_PLACES = {
    "europe": r"united kingdom|great britain|\buk\b|england|scotland|(?<!south )wales|northern ireland|london|manchester|edinburgh|glasgow|bristol|"
              r"cambridge|oxford|leeds|birmingham|belfast|cardiff|reading|brighton|newcastle|sheffield|nottingham|liverpool|"
              r"ireland|dublin|cork|galway|limerick|netherlands|holland|amsterdam|rotterdam|utrecht|eindhoven|the hague|den haag|delft|leiden|haarlem|groningen|"
              r"germany|deutschland|berlin|munich|münchen|hamburg|frankfurt|cologne|köln|stuttgart|düsseldorf|dusseldorf|leipzig|dresden|karlsruhe|nuremberg|nürnberg|"
              r"hanover|hannover|bonn|heidelberg|darmstadt|france|paris|lyon|toulouse|bordeaux|nantes|lille|marseille|nice|sophia antipolis|grenoble|"
              r"montpellier|rennes|strasbourg|belgium|brussels|bruxelles|antwerp|antwerpen|ghent|gent|leuven|liège|"
              r"spain|españa|madrid|barcelona|valencia|seville|sevilla|malaga|málaga|bilbao|portugal|lisbon|lisboa|porto|braga|coimbra|"
              r"italy|milan|milano|rome|roma|turin|torino|bologna|florence|austria|vienna|wien|graz|linz|switzerland|zurich|zürich|geneva|genève|"
              r"lausanne|basel|bern|zug|sweden|stockholm|gothenburg|göteborg|malmö|malmo|denmark|copenhagen|aarhus|norway|oslo|bergen|"
              r"finland|helsinki|espoo|tampere|iceland|reykjavik|poland|warsaw|warszawa|krakow|kraków|wroclaw|wrocław|gdansk|gdańsk|poznan|poznań|"
              r"czech|prague|praha|brno|slovakia|bratislava|slovenia|ljubljana|croatia|zagreb|serbia|belgrade|novi sad|bulgaria|sofia|"
              r"estonia|tallinn|lithuania|vilnius|latvia|riga|luxembourg|greece|athens|thessaloniki|cyprus|limassol|nicosia|malta|"
              r"romania|bucharest|cluj|iasi|hungary|budapest|europe|european|\beu\b|emea|\bcet\b|\bcest\b",
    "gulf": r"united arab emirates|\buae\b|dubai|abu dhabi|sharjah|ajman|saudi|\bksa\b|riyadh|jeddah|dammam|khobar|neom|qatar|doha|kuwait|bahrain|manama|oman|muscat",
    "world": r"canada|toronto|vancouver|montreal|ottawa|calgary|waterloo|australia|sydney|melbourne|brisbane|perth|adelaide|new zealand|auckland|wellington|"
             r"singapore|japan|tokyo|osaka|hong kong|malaysia|kuala lumpur|korea|seoul|taiwan|taipei|united states|\busa\b|\bus\b|new york|san francisco|"
             r"seattle|austin|boston|chicago|los angeles|denver|atlanta|miami|washington|bay area|silicon valley",
    "remote": r"remote|anywhere|worldwide|global|distributed|work from home|wfh",
    "tunisia": r"tunisia|tunisie|tunis|sfax|sousse|ariana|\blac\b",
}
# "Berlin, DE", "Remote - GB": ISO codes, upper case only (so "in" or "de" inside words never match). Not "DE"/"IN"
# style US states: Delaware is the only clash, and a Delaware role is rare.
# Recruitee and Personio write them in lower case at the end ("Cholet, fr", "Lund, se"): accepted there too.
_EU_CODES = "GB|UK|IE|NL|DE|FR|BE|LU|ES|PT|IT|AT|CH|SE|DK|NO|FI|IS|PL|CZ|SK|SI|HR|RS|BG|RO|HU|GR|CY|MT|EE|LT|LV"
_TAIL = r"\s*(?:\(?(?:remote|hybrid|onsite|on-site)\)?\s*)?$"


def _codes(codes):
    return re.compile(rf"(?:^|[,(\-/|]\s*)(?:{codes})\b(?!\.)|,\s*(?i:{codes}){_TAIL}")


COUNTRY_CODES = {"europe": _codes(_EU_CODES), "gulf": _codes("AE|SA|QA|KW|BH|OM"), "tunisia": _codes("TN")}
ELSEWHERE_CODES = re.compile(rf",\s*(?:in|br|mx|ar|co|cl|pe|ph|id|vn|th|cn|pk|bd|lk|ng|ke|za|eg|ma|tr|il|ua|ru|by|am|ge|kz){_TAIL}", re.I)
US_ONLY = re.compile(r"remote.{0,12}\b(us|usa|united states|canada|us only|north america|americas)\b|\b(us|usa|u\.s\.)[- ]only|\b(us|usa)[- ]remote\b", re.I)
# Places we do not search: a location naming only these is dropped. Anything else that names no known place
# ("Hybrid", "Multiple locations", "Office") is kept: the posting decides.
ELSEWHERE = re.compile(r"india|bangalore|bengaluru|hyderabad|pune|chennai|mumbai|delhi|noida|gurgaon|gurugram|pakistan|lahore|karachi|"
                       r"bangladesh|dhaka|sri lanka|nepal|philippines|manila|indonesia|jakarta|vietnam|ho chi minh|hanoi|thailand|bangkok|china|"
                       r"shanghai|beijing|shenzhen|brazil|brasil|são paulo|sao paulo|rio de janeiro|mexico|méxico|argentina|buenos aires|colombia|"
                       r"bogot|chile|santiago|peru|lima|uruguay|costa rica|nigeria|lagos|kenya|nairobi|south africa|cape town|johannesburg|"
                       r"egypt|cairo|morocco|casablanca|algeria|turkey|türkiye|istanbul|israel|tel aviv|ukraine|kyiv|kiev|russia|moscow|belarus|"
                       r"armenia|georgia|tbilisi|kazakhstan|uzbekistan|jordan|amman|lebanon|beirut|"
                       r"\b[A-Z][a-z]+,\s*(CA|NY|TX|WA|MA|IL|CO|GA|FL|NC|VA|PA|OR|AZ|UT|MN|OH|MI|NJ|MD|TN)\b", re.I)


def place_regions(loc):
    """Which of his regions a location string names (empty when it names none)."""
    hit = [r for r, rx in REGION_PLACES.items() if re.search(rx, loc, re.I)]
    hit += [r for r, rx in COUNTRY_CODES.items() if r not in hit and rx.search(loc)]
    return hit


def place_ok(loc):
    loc = loc or ""
    if not loc.strip():
        return True
    hit = place_regions(loc)
    if not hit:
        return not (ELSEWHERE.search(loc) or ELSEWHERE_CODES.search(loc))  # "Hybrid", "Multiple locations": the posting decides
    if US_ONLY.search(loc) and not set(hit) - {"remote", "world"}:
        return False  # remote for US residents only: he cannot take it
    return any(settings.region_on(r) for r in hit)


CORE_TITLE = candidate.words(candidate.KW["coreWords"], "core")
SOLID_TITLE = candidate.words(candidate.KW["solidWords"], "solid")


def title_fit(title):
    """0 to 3: how much of his Core stack (cv/SKILLS.md) the title names. Used to read the best roles first."""
    return min(3, 2 * len(set(m.group(0).lower() for m in CORE_TITLE.finditer(title))) + (1 if SOLID_TITLE.search(title) else 0))


# Main languages in a posting: his own, and the ones that make it a role he cannot take (SEARCH.md section 4).
HIS_LANGS = candidate.lang_patterns(candidate.KW["langs"], "langs")
NOT_HIS = candidate.lang_patterns(candidate.KW["notLangs"], "notLangs")


def stack_line(text):
    """'his: PHP 6, TypeScript/JS 3 | not his: Go 9 => main language looks like Go': helps judge the main language fast."""
    count = lambda rx: len(re.findall(rx, text, re.I))  # noqa: E731
    his = {k: count(v) for k, v in HIS_LANGS.items()}
    other = {k: count(v) for k, v in NOT_HIS.items()}
    top_his = max(his.values()) if his else 0
    top_other_name, top_other = max(other.items(), key=lambda kv: kv[1]) if other else ("", 0)
    line = ("his: " + (", ".join(f"{k} {v}" for k, v in his.items() if v) or "none") + " | not his: "
            + (", ".join(f"{k} {v}" for k, v in other.items() if v) or "none"))
    if top_other >= 2 and top_other > top_his:
        line += f" => main language looks like {top_other_name}: drop unless the text says otherwise"
    elif top_his == 0:
        line += " => none of his languages named: check the stack"
    return line


def scan(out_path=None, show_all=False, max_age=30, only=(), skip=()):
    """Prints only what Claude still has to judge: roles NEW since the last scan (older ones were judged
    then), in a region switched on, posted within `max_age` days or undated. Tokens therefore follow the
    number of new postings, not the number of companies. --all prints every role that passes the filters.
    Boards that failed for a temporary reason (429, 5xx, timeout) get one slow second pass, so the
    routine never has to run the scan again."""
    if not settings.tool_on("companyBoards"):
        print("Company boards are switched off in Settings.")
        return
    started = time.time()
    items = [it for it in companies() if (not only or it[1] in only) and it[1] not in skip]
    rows, missing = collect(items, minutes=10)
    retry = [it for it, why in missing if why not in ("HTTP 404", "HTTP 410")]
    if retry and not ABANDONED[0]:
        wait = 120 if any(ats == "workable" for _, ats in retry) else 60
        print(f"{len(retry)} board(s) failed for a temporary reason; second pass in {wait} s, slowly...", file=sys.stderr, flush=True)
        time.sleep(wait)
        REFUSED.clear()
        rows2, missing2 = collect(retry, minutes=5, workers=4)
        rows += rows2
        missing = [(it, why) for it, why in missing if it not in retry] + missing2
    gone = [it for it, why in missing if why in ("HTTP 404", "HTTP 410")]
    missing = [(it, why) for it, why in missing if it not in gone]
    seen = load_seen()
    board = board_urls()
    for r in rows:
        r["age"] = age(r)
        r["new"] = seen is None or r["url"] not in seen
    placed = [r for r in rows if place_ok(r["loc"]) and r["url"] not in board]
    show = [r for r in placed if (show_all or r["new"]) and (r["age"] is None or r["age"] <= max_age)]
    # Europe and Tunisia first (his priority), then the rest; within each, fresh (3 days) first, then the titles
    # that name most of his Core stack, then the newest.
    first = re.compile(REGION_PLACES["europe"] + "|" + REGION_PLACES["tunisia"], re.I)
    for r in show:
        r["fit"] = title_fit(r["title"])
    show.sort(key=lambda r: (0 if first.search(r["loc"] or "") else 1, 0 if r["age"] is not None and r["age"] <= 3 else 1,
                             -r["fit"], r["age"] if r["age"] is not None else 99, r["company"], r["title"]))
    if out_path:
        pathlib.Path(out_path).write_text(json.dumps(show, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{len(items)} companies read in {time.time() - started:.0f}s: {len(rows)} roles with a fitting title, "
          f"{len(placed)} in your regions, {len(show)} to judge ({'all' if show_all else 'NEW since the last scan'}, posted within {max_age} days or undated). "
          f"Boards not reached: {len(missing)}; boards gone (404, remove them from the company list): {len(gone)}.")
    if show:
        print("Columns: flags | fit (0-3: his Core stack in the title) | company@ats | title | location | posted (age) | deadline | id | url.  "
              "Europe and Tunisia first, then FRESH, then best fit.")
    for r in show:
        flags = " ".join(x for x in ("NEW" if r["new"] else "", "FRESH" if r["age"] is not None and r["age"] <= 3 else "", "CLOSING" if r.get("deadline") else "") if x) or "-"
        when = f"{r['posted']} ({r['age']}d)" if r.get("posted") else "date unknown"
        print(f"{flags} | fit {r['fit']} | {r['company']}@{r['ats']} | {r['title']} | {r['loc']} | {when} | deadline {r.get('deadline') or '-'} | id={r['id']} | {r['url']}")
    save_seen(seen, rows)
    if missing:
        print(f"Not reached after two passes ({len(missing)}; write them in the run log note, do not run the scan again): "
              + ", ".join(f"{s}@{a} ({why})" for (s, a), why in missing[:60]) + (" ..." if len(missing) > 60 else ""))
    if gone:
        print("Boards gone: " + ", ".join(f"{s}@{a}" for s, a in gone[:40]))
    if ABANDONED[0]:
        sys.stdout.flush()
        os._exit(0)  # boards still hanging are not waited for


# Hard rules that can be read from the text, so a role is dropped before it is read in full (SEARCH.md section 4).
YEARS = re.compile(r"(?<![\d.])(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*\d{1,2}\s*)?\+?\s*(?:or more\s+)?years?", re.I)
WORD_NUMBERS = {w: str(i) for i, w in enumerate("one two three four five six seven eight nine ten".split(), 1)}
WORD_YEARS = re.compile(r"\b(one|two|three|four|five|six|seven|eight|nine|ten)\b(?=\s*(?:\(\d+\)\s*)?\+?\s*(?:or more\s+)?years?)", re.I)
# "We have 10 years of experience in fintech" is about the company, not what it asks.
ABOUT_US = re.compile(r"\bwe(?:'ve| have| bring| are| were)\b|\b(company|founded|our team|our founders)\b", re.I)
# A language the posting really asks for: in a sentence with a "required" word, and not called a plus nearby.
LANGUAGES = re.compile(r"\b(german|dutch|french|deutsch|nederlands)\b", re.I)
LANG_NEED = re.compile(r"fluen\w*|native|business[- ]level|proficien\w*|excellent|very good|strong|\b[CB][12]\b|required|must|mandatory|essential|speak", re.I)
LANG_NICE = re.compile(r"plus|nice to have|bonus|advantage|beneficial|desirable|preferred|welcome|ideally|optional|not required|no need|isn.t required", re.I)
NATIONALS = re.compile(r"\b(saudi|emirati|uae|qatari|kuwaiti|omani|bahraini)\s+nationals?\b|nationals only|citizens only|saudi[sz]ation|emirati[sz]ation", re.I)
# 2026 visa salary floors, yearly gross EUR: Germany EU Blue Card for IT (shortage rate); Netherlands highly skilled
# migrant under 30 (EUR 4,357 a month x 12).
VISA_FLOOR = {"Germany": (45934, re.compile(r"germany|deutschland|berlin|munich|münchen|hamburg|frankfurt|cologne|köln|stuttgart|düsseldorf|leipzig", re.I)),
              "Netherlands": (52284, re.compile(r"netherlands|amsterdam|rotterdam|utrecht|eindhoven|the hague|den haag", re.I))}
EUR_YEAR = re.compile(r"(?:€|eur)\s?(\d{2,3})(?:[,.\s](\d{3})|\s?k\b)|(\d{2,3})(?:[,.\s](\d{3})|\s?k)\s?(?:€|eur)", re.I)


def years_asked(text):
    """Highest minimum number of years of experience the posting asks for, or None."""
    best = None
    text = WORD_YEARS.sub(lambda m: WORD_NUMBERS[m.group(1).lower()], text)
    for m in YEARS.finditer(text):
        # "experience" must be in the same sentence, close to the number ("5+ years of experience", "experience: 5 years").
        before = re.split(r"[.;!?\n•]\s", text[max(0, m.start() - 50): m.start()])[-1]
        after = re.split(r"[.;!?\n•]\s", text[m.end(): m.end() + 50])[0]
        n = int(m.group(1))
        if "experien" in (before + after).lower() and not ABOUT_US.search(before) and 1 <= n <= 15 and (best is None or n > best):
            best = n
    return best


def languages_needed(text):
    """German, Dutch or French the posting asks for. Each sentence is read alone ("Fluent English; German is a
    plus" asks for no German), and a nice-to-have word right next to the language cancels it."""
    out = set()
    for sentence in re.split(r"[.;!?\n•]\s*", text):
        for m in LANGUAGES.finditer(sentence):
            before = re.split(r"[,(:]", sentence[max(0, m.start() - 25): m.start()])[-1]
            after = re.split(r"[,)]", sentence[m.end(): m.end() + 30])[0]
            if LANG_NEED.search(sentence) and not LANG_NICE.search(before + " " + after):
                out.add(m.group(1).lower().replace("deutsch", "german").replace("nederlands", "dutch"))
    return out


def yearly_eur(text):
    """Highest yearly salary in euros stated in the text (15k to 300k), or None."""
    best = None
    for m in EUR_YEAR.finditer(text):
        head, tail = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        value = int(head) * 1000 + (int(tail) if tail else 0) if tail or "k" in m.group(0).lower() else None
        if value and 15000 <= value <= 300000 and (best is None or value > best):
            best = value
    return best


def signals(text):
    positive = NO_VISA.sub(" ", text)  # "we do not offer visa sponsorship" must not count as sponsorship
    found = [name for name, rx in SIGNALS if rx.search(positive)]
    if NO_VISA.search(text):
        found.append("WARNING: says no sponsorship or needs existing right to work")
    years = years_asked(text)
    if years and years >= 6:
        found.append(f"ASKS 6+ YEARS ({years})")
    elif years == 5:
        found.append("ASKS 5 YEARS")
    found += [f"NEEDS {lang.upper()}" for lang in sorted(languages_needed(text))]
    if NATIONALS.search(text):
        found.append("NATIONALS ONLY")
    pay = yearly_eur(text)
    for country, (floor, place) in VISA_FLOOR.items():
        if pay and pay < floor and place.search(text):
            found.append(f"SALARY BELOW VISA FLOOR ({country}: €{pay:,} < €{floor:,})")
    return found


def describe(ats, company, job):
    jid = job.rstrip("/").split("/")[-1].split("?")[0]
    if ats == "greenhouse":
        j = json.loads(get(f"https://boards-api.greenhouse.io/v1/boards/{company}/jobs/{jid}?content=true"))
        head = f"{j['title']} | {j['location']['name']} | first published {day(j.get('first_published'))} | updated {day(j.get('updated_at'))} | deadline {day(j.get('application_deadline')) or '-'}"
        text = clean(j.get("content"))
    elif ats == "lever":
        j = json.loads(get(f"https://api.lever.co/v0/postings/{company}/{jid}"))
        lists = " ".join(f"{l['text']}: {clean(l['content'])}" for l in j.get("lists", []))
        head, text = f"{j['text']} | {j.get('categories')} | posted {day(j.get('createdAt'))}", f"{j.get('descriptionPlain', '')} {lists} {j.get('additionalPlain', '')}"
    elif ats == "ashby":
        d = json.loads(get(f"https://api.ashbyhq.com/posting-api/job-board/{company}?includeCompensation=true"))
        j = next(x for x in d["jobs"] if x["id"] == jid or jid in x["jobUrl"])
        comp = (j.get("compensation") or {}).get("compensationTierSummary") or ""
        head, text = f"{j['title']} | {j.get('location')} | {j.get('employmentType')} | published {day(j.get('publishedAt'))} | {comp}", j.get("descriptionPlain", "")
    elif ats == "smartrecruiters":
        j = json.loads(get(f"https://api.smartrecruiters.com/v1/companies/{company}/postings/{jid}"))
        sections = (j.get("jobAd") or {}).get("sections", {})
        head, text = f"{j['name']} | {(j.get('location') or {}).get('fullLocation')} | released {day(j.get('releasedDate'))}", " ".join(clean(v.get("text")) for v in sections.values())
    elif ats == "workable":
        j = json.loads(get(f"https://apply.workable.com/api/v2/accounts/{company}/jobs/{jid}"))
        head, text = f"{j['title']} | {j.get('location')} | {j.get('type')} | published {day(j.get('published'))}", f"{clean(j.get('description'))} REQUIREMENTS: {clean(j.get('requirements'))} BENEFITS: {clean(j.get('benefits'))}"
    else:
        sys.exit("describe supports greenhouse, lever, ashby, smartrecruiters, workable; open other pages with WebFetch")
    print(head)
    print("SIGNALS: " + (", ".join(signals(f"{head} {text}")) or "none found"))
    print("STACK: " + stack_line(f"{head} {text}"))
    print(text[:8000])


BASIC_FIELDS = re.compile(r"^(first name|last name|e-?mail|phone|resume.*|cv)$", re.I)


def questions(ats, company, job):
    """The application form's questions, so the search can prepare answers (SEARCH.md step 10b). Greenhouse publishes
    them; for the other systems, open the apply page with WebFetch and ask for its questions."""
    jid = job.rstrip("/").split("/")[-1].split("?")[0]
    if ats != "greenhouse":
        sys.exit(f"{ats}: questions are not published by API; WebFetch the apply page and ask for every question, "
                 "whether it is required, and its options.")
    d = json.loads(get(f"https://boards-api.greenhouse.io/v1/boards/{company}/jobs/{jid}?questions=true"))
    for q in d.get("questions", []):
        label = clean(q.get("label"))
        if BASIC_FIELDS.match(label):
            continue
        fields = q.get("fields") or []
        kinds = ", ".join(sorted({f.get("type", "") for f in fields}))
        options = [clean(v.get("label")) for f in fields for v in (f.get("values") or [])]
        print(f"- {label}{' (required)' if q.get('required') else ''} [{kinds}]" + (f" options: {' / '.join(options[:12])}" if options else ""))
    for c in d.get("compliance") or []:
        for q in c.get("questions") or []:
            print(f"- {clean(q.get('label'))} [equal-opportunity, voluntary]")


# ---------- Hacker News "Who is hiring?" (monthly thread, many small product companies, often visa-friendly) ----------
def hn_posts(days=None):
    d = json.loads(get("https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=10"))
    story = next((h for h in d["hits"] if h["title"].lower().startswith("ask hn: who is hiring")), None)
    if not story:
        return None, []
    sid = story["objectID"]
    q = f"https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_{sid}&hitsPerPage=1000"
    if days:
        since = int((dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=float(days))).timestamp())
        q += f"&numericFilters=created_at_i>{since}"
    hits = json.loads(get(q)).get("hits", [])
    out = []
    for h in hits:
        if str(h.get("parent_id")) != str(sid):
            continue  # replies, not job posts
        text = clean(h.get("comment_text"))
        head = text.split("  ")[0][:200]
        if not STACK.search(text) or not MOVE.search(text):
            continue
        if HN_SKIP.search(text[:500]):
            continue  # job seekers' own posts, US-only roles, filled roles
        if SENIOR.search(head) and not LEVEL_OK.search(head):
            continue
        sig = signals(text)
        if not any(s in sig for s in ("Visa sponsorship", "Relocation package")) and re.search(r"\bvisa\b", text, re.I):
            sig.append("Mentions visa")
        out.append(dict(id=h["objectID"], url=f"https://news.ycombinator.com/item?id={h['objectID']}", posted=day(h.get("created_at")),
                        head=head, signals=sig, text=text))
    return story["title"], out


def hn(days=None):
    if not settings.tool_on("hackerNews"):
        print("Hacker News is switched off in Settings.")
        return
    title, posts = hn_posts(days)
    if title is None:
        sys.exit("No 'Who is hiring?' thread found.")
    # The thread lasts a month: posts judged in an earlier run are not listed again (tools/seen.json).
    seen, board = load_seen() or {}, board_urls()
    new = [p for p in posts if p["url"] not in seen and p["url"] not in board]
    print(f"{title}: {len(posts)} posts with your stack and visa, relocation or remote{f' (last {days} days)' if days else ''}; "
          f"{len(new)} NEW since the last run (the others were judged before).")
    for p in sorted(new, key=lambda p: p["posted"], reverse=True):
        print(f"- {p['posted']} | {p['head']} | {', '.join(p['signals']) or '-'} | {p['url']}")
    mark_seen(p["url"] for p in new)


# ---------- official visa sponsor registers ----------
def _cached(name, url, max_age_h=20):
    path = pathlib.Path(tempfile.gettempdir()) / name
    if not path.exists() or (dt.datetime.now().timestamp() - path.stat().st_mtime) > max_age_h * 3600:
        path.write_bytes(get(url, headers={"Accept": "*/*"}, timeout=90))
    return path.read_text(encoding="utf-8", errors="replace")


def _norm(s):
    return re.sub(r"\b(ltd|limited|plc|llp|inc|gmbh|b\.?v\.?|n\.?v\.?|sas|sa|ag|uk|group|holdings?|technologies|technology)\b|[^a-z0-9 ]", " ", s.lower()).split()


def uk_register():
    """Lines of the UK Home Office register of licensed sponsors (updated every working day), and its file name."""
    meta = json.loads(get("https://www.gov.uk/api/content/government/publications/register-of-licensed-sponsors-workers"))
    csv_url = next(a["url"] for a in meta["details"]["attachments"] if a.get("content_type") == "text/csv")
    return _cached("uk_sponsors.csv", csv_url).splitlines()[1:], csv_url.rsplit("/", 1)[-1]


def nl_register():
    """Names on the Dutch IND public register of recognised sponsors (labour and highly skilled migrants)."""
    nl_html = _cached("nl_sponsors.html", "https://ind.nl/en/public-register-recognised-sponsors/public-register-regular-labour-and-highly-skilled-migrants")
    return set(clean(x) for x in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", nl_html, re.S))


def sponsor(name):
    want = _norm(name)
    if not want:
        sys.exit("Give a company name.")
    lines, file_name = uk_register()
    uk = [l for l in lines if _norm(l.split(",")[0])[:len(want)] == want]
    print(f"UK register ({file_name}): {len(uk)} match(es)")
    for l in uk[:8]:
        print("  " + l.strip())
    nl = sorted(n for n in nl_register() if _norm(n)[:len(want)] == want)
    print(f"Netherlands IND register: {len(nl)} match(es)")
    for n in nl[:8]:
        print("  " + n)
    if uk or nl:
        print("=> Verified sponsor" + (" (UK)" if uk else "") + (" (NL)" if nl else ""))


# ---------- is a posting still open? (rules adapted from OpenJobs' liveness-core, MIT) ----------
EXPIRED = re.compile("|".join([
    r"job (is )?no longer available", r"job.*no longer open", r"position has been filled", r"this job has expired",
    r"job posting has expired", r"no longer accepting applications", r"this (position|role|job) (is )?no longer",
    r"this job (listing )?is closed", r"job (listing )?not found", r"the page you are looking for doesn.t exist",
    r"diese stelle (ist )?(nicht mehr|bereits) besetzt", r"offre (expirée|n'est plus disponible)", r"cette offre (a expiré|n'est plus)",
]), re.I)
APPLY = re.compile(r"\bapply\b|\bpostuler\b|\bbewerben\b|\bsolicitar\b|submit application|easy apply|start application", re.I)


def alive(urls):
    """Prints OPEN, CLOSED or UNSURE for each posting link (no browser needed)."""
    for u in urls:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA, "Accept": "text/html", "Accept-Language": "en-US,en;q=0.9"})
            with urllib.request.urlopen(req, timeout=25) as r:
                final, body = r.geturl(), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            print(f"{'CLOSED' if e.code in (404, 410) else 'UNSURE'} | HTTP {e.code} | {u}")
            continue
        except Exception as e:
            print(f"UNSURE | {type(e).__name__} | {u}")
            continue
        text = clean(re.sub(r"<(script|style)[\s\S]*?</\1>", " ", body))
        if re.search(r"[?&]error=true", final):
            print(f"CLOSED | redirected to {final} | {u}")
        elif EXPIRED.search(text):
            print(f"CLOSED | page says: {EXPIRED.search(text).group(0)} | {u}")
        elif APPLY.search(text):
            print(f"OPEN | apply button found | {u}")
        else:
            print(f"UNSURE | {len(text)} characters, no apply button (page may need a browser: open it) | {u}")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    a = sys.argv[1:]
    if a[:1] == ["alive"] and len(a) > 1:
        alive(a[1:])
    elif a[:1] == ["scan"]:
        rest = [x for x in a[1:] if not x.startswith("--")]
        opt = lambda name: tuple(v for x in a if x.startswith(f"--{name}=") for v in x.split("=", 1)[1].split(",") if v)  # noqa: E731
        scan(rest[0] if rest else None, show_all="--all" in a, only=opt("ats"), skip=opt("skip-ats"))
    elif a[:1] == ["describe"] and len(a) == 4:
        describe(*a[1:])
    elif a[:1] == ["questions"] and len(a) == 4:
        questions(*a[1:])
    elif a[:1] == ["hn"]:
        hn(a[1] if len(a) > 1 else None)
    elif a[:1] == ["sponsor"] and len(a) > 1:
        sponsor(" ".join(a[1:]))
    else:
        sys.exit(__doc__)
