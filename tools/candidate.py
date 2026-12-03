"""The candidate's search keywords, from their Profile page (Profile > Keywords).

`python3 tools/db.py pull` writes tools/profile/keywords.json (plus SKILLS.md, APPLY.md, WANTS.md, ABOUT.md and the
base CVs) from the profile saved in the board. Every tool builds its title filters and queries from here, so the
search follows whoever it runs for. A missing field falls back to DEFAULT_KW (the first user's keywords: back end, DevSecOps).

Patterns are regular-expression fragments matched as whole words, case-insensitive. A fragment that does not
compile is left out (and named once on stderr) instead of stopping the search.
"""
import json
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
DIR = HERE / "profile"
FILE = DIR / "keywords.json"

# Titles a role must match: back end, full stack, DevSecOps / application security (the defaults).
DEFAULT_KW = {
    # "tech" (software, IT, security, data) or another sector ("pharmacy", "healthcare", "finance"...): outside tech,
    # the tools made for software jobs (company boards, developer job sites, Hacker News) switch themselves off.
    "sector": "tech",
    # Words a LinkedIn/Indeed search adds to the search terms ("php developer"); empty outside tech when the terms are
    # already job titles ("pharmacist", "pharmacien d'officine").
    "roleWords": ["developer", "engineer"],
    "frRoleWords": ["développeur", "ingénieur", "developer", "engineer"],
    # Titles kept even when they hold a generic "drop" word (e.g. "pharmacy manager" when managers are welcome).
    "keepWords": [],
    "titleWords": [
        r"back.?end", r"full.?stack", r"software (engineer|developer|development)", r"sde", r"php", r"laravel", r"symfony",
        r"java", r"spring( boot)?", r"j2ee", r"python", r"django", r"fastapi", r"flask", r"angular", r"vue(\.?js)?",
        r"web (developer|engineer)", r"api", r"product engineer", r"application engineer", r"integration engineer",
        r"devsecops", r"dev ?sec ?ops", r"application security", r"appsec", r"product security", r"software security",
        r"security engineer", r"cloud security", r"security software", r"secure (software|development)", r"devops",
        r"platform engineer", r"developer", r"d[ée]veloppeur",
        r"ing[ée]nieur (logiciel|d[ée]veloppement|full|back|web|devsecops|s[ée]curit[ée])",
    ],
    # Titles dropped on top of the generic list (seniority, contracts, non-engineering roles): stacks they lack.
    "avoidWords": [
        r"android", r"ios", r"swift", r"react native", r"react", r"node(\.?js)?", r"nestjs", r"flutter", r"mobile",
        r"soc analyst", r"penetration tester", r"pentester", r"grc", r"kotlin", r"golang", r"go(?![- ]to[- ]market)",
        r"ruby", r"rails", r"scala", r"rust", r"elixir", r"haskell", r"salesforce", r"sap", r"abap",
    ],
    # Same, for patterns that are not whole words.
    "avoidRaw": [r"\.net\b", r"c#", r"c\+\+"],
    # Their stack named in a posting's text (Hacker News filter).
    "stackWords": [r"php", r"laravel", r"symfony", r"java", r"spring boot", r"python", r"flask", r"fastapi", r"django",
                   r"vue(\.?js)?", r"angular", r"full.?stack", r"back.?end", r"devsecops", r"appsec", r"application security"],
    # Reading order ("fit" 0 to 3): Core words in a title count twice, Solid words once.
    "coreWords": [r"php", r"laravel", r"devsecops", r"dev ?sec ?ops", r"application security", r"appsec", r"product security",
                  r"full.?stack", r"back.?end"],
    "solidWords": [r"java", r"spring( boot)?", r"python", r"flask", r"django", r"fastapi", r"angular", r"vue(\.?js)?",
                   r"javascript", r"symfony", r"security", r"devops", r"web", r"api", r"product engineer"],
    # Main languages: theirs, and the ones that make a role not theirs (the STACK line of `describe`).
    "langs": {"PHP": r"\bphp\b|laravel|symfony", "Java": r"\bjava\b(?!script)|spring boot|\bspring\b",
              "Python": r"\bpython\b|fastapi|django|flask", "JS (Angular/Vue)": r"\bangular|\bvue|\bjavascript"},
    "notLangs": {"Node/TS": r"node\.?js|\bnest(js)?\b|typescript", "React": r"\breact\b(?! native)", "Dart/Flutter": r"flutter|\bdart\b",
                 "Go": r"\bgolang\b|\bgo\b(?=[ ,/)]|$)(?![- ]to[- ]market)", "Kotlin": r"\bkotlin\b", "C#/.NET": r"c#|\.net\b",
                 "Ruby": r"\bruby\b|\brails\b", "Scala": r"\bscala\b", "Rust": r"\brust\b", "Elixir": r"\belixir\b",
                 "Swift": r"\bswift\b", "C++": r"c\+\+"},
    # Plain search terms (LinkedIn/Indeed through JobSpy, JobsPipe titles, investor job boards, job sites).
    "searchTerms": ["php", "laravel", "symfony", "java", "spring boot", "python", "flask", "django", "angular", "vue",
                    "backend", "back-end", "full stack", "fullstack", "devsecops", "application security", "appsec",
                    "product security"],
    "frTerms": ["php", "laravel", "symfony", "java", "spring boot", "python", "django", "angular", "vue", "full stack",
                "backend", "back-end", "devsecops", "sécurité applicative"],
    "boardTerms": ["software engineer", "backend", "full stack", "developer", "devsecops", "security engineer"],
    "jobspipeTitles": ["backend", "back-end", "back end", "full stack", "full-stack", "fullstack", "software engineer",
                       "software developer", "web developer", "php", "laravel", "symfony", "java", "spring", "python",
                       "django", "flask", "fastapi", "angular", "vue", "api engineer", "product engineer", "devsecops",
                       "application security", "appsec", "product security", "security engineer"],
    "jobspipeAvoid": ["node", "react", "flutter", "golang", "go engineer", "go developer", "kotlin", ".net", "c#", "ruby",
                      "rails", "android", "ios engineer", "ios developer", "swift", "react native", "soc analyst"],
}

# Never the role, whoever the candidate is: seniority, internships and short contracts (keepWords can save a title).
GENERIC_AVOID = [
    r"senior", r"sr", r"staff", r"lead", r"leader", r"principal", r"head of", r"manager", r"director", r"architect",
    r"intern", r"interns", r"internship", r"working student", r"werkstudent", r"student", r"trainee", r"traineeship",
    r"junior", r"jr", r"graduates?", r"new grad", r"early career", r"volunteer", r"stage", r"stagiaire", r"alternance",
    r"alternant", r"apprenti\w*", r"contract", r"contractor", r"freelance", r"ftc", r"fixed.term", r"temporary",
    r"nationals only",
]
# Tech profiles only: roles next to software engineering that are not it.
TECH_AVOID = [
    r"data scien\w*", r"machine learning", r"ml", r"qa", r"quality assurance", r"test (engineer|automation|analyst)",
    r"testing engineer", r"in test", r"sdet", r"tester", r"site reliability", r"embedded", r"firmware",
    r"support engineer", r"technical support", r"it support", r"support specialist", r"application support", r"sales",
    r"solutions engineer", r"forward deployed", r"devrel", r"developer relations", r"advocate", r"recruit\w*",
    r"designer", r"analyst", r"business developer", r"vp", r"cto", r"chief",
]


def _load():
    try:
        raw = json.loads(FILE.read_text(encoding="utf-8"))
    except Exception:
        raw = {}
    kw = json.loads(json.dumps(DEFAULT_KW))
    raw = raw if isinstance(raw, dict) else {}
    # A profile from outside tech must not inherit the tech defaults: only its own lists count.
    if str(raw.get("sector") or "tech").strip().lower() != "tech":
        kw = {k: ([] if isinstance(v, list) else {} if isinstance(v, dict) else v) for k, v in kw.items()}
    for k, v in raw.items():
        if k in kw and isinstance(v, type(kw[k])) and (v or k in ("roleWords", "frRoleWords", "keepWords")):
            kw[k] = v
    kw["sector"] = str(kw.get("sector") or "tech").strip().lower() or "tech"
    return kw


KW = _load()
FROM_PROFILE = FILE.exists()


def _ok(fragments, label):
    good = []
    for f in fragments:
        try:
            re.compile(str(f))
            good.append(str(f))
        except re.error:
            print(f"profile: left out a bad {label} pattern: {f!r}", file=sys.stderr)
    return good


def words(fragments, label, tail=r"\b"):
    """One regex: any fragment as a whole word."""
    good = _ok(fragments, label) or [r"(?!x)x"]
    return re.compile(r"\b(" + "|".join(good) + ")" + tail, re.I)


def lang_patterns(d, label):
    return {k: v for k, v in d.items() if _ok([v], label)}


def is_tech():
    return KW["sector"] == "tech"


class TitleFilter:
    """Drops a title on a generic or candidate "avoid" word, unless a keepWords pattern names it (same .search API as
    a compiled regex, so the tools use it like one)."""

    def __init__(self):
        generic = GENERIC_AVOID + (TECH_AVOID if is_tech() else [])
        raw = _ok(KW["avoidRaw"], "avoidRaw")
        self.bad = re.compile(words(generic + KW["avoidWords"], "avoid").pattern + ("|" + "|".join(raw) if raw else ""), re.I)
        self.keep = words(KW["keepWords"], "keep") if KW["keepWords"] else None

    def search(self, title):
        if self.keep and self.keep.search(title):
            return None
        return self.bad.search(title)


def skip_if_not_tech(tool):
    """The tools made for software jobs stop here for another sector (the run log notes them as off)."""
    if not is_tech():
        print(f"OFF: {tool} reads software job sources only, and this profile's sector is {KW['sector']!r}. "
              "Mark it \"off\" in the run log with the note \"not a tech profile\".")
        sys.exit(0)


def query(terms, roles):
    """(terms) (roles) for LinkedIn/Indeed: "php developer"; just (terms) when there are no role words."""
    return or_query(terms) + (" " + or_query(roles) if roles else "")


def or_query(terms):
    """("php" OR "spring boot" ...) for LinkedIn/Indeed boolean search."""
    return "(" + " OR ".join(f'"{t}"' if " " in t or "." in t else t for t in terms) + ")"
