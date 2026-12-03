"""The job search's data in MongoDB, through the board's robot API.

Needs the env var ROBOT_KEY (same value as in Vercel). Optional BOARD_API
(default https://jobfoussama.vercel.app/api/robot), and VERCEL_BYPASS for a protected Preview deployment.

usage:
  python3 tools/db.py plan           FIRST command of every run: GO (new, resume or manual, with the manual
                                     options) or STOP (today's search is done, or another one is running)
  python3 tools/db.py pull           start of a run: empties old Trash (Settings > trash days), then writes
                                     tools/settings.json (his Settings page, with a manual run's options
                                     applied), tools/offers.json (offers on the board), tools/skip.json,
                                     tools/seen.json and tools/run.json (this run's live log, saved at once)
  python3 tools/db.py save [--seen]  during a run, after every source: uploads tools/offers.json, tools/skip.json
                                     and tools/run.json (still "running"), so nothing found is lost if the run is
                                     cut off. --seen also uploads tools/seen.json: only once every role the scans
                                     listed has been judged. Safe to repeat.
  python3 tools/db.py push           end of a run: save --seen, then marks the run log "done"
  python3 tools/db.py settings       prints his settings (regions, tools and sites on/off, search rules)
  python3 tools/db.py setup-pull     the setup run (SETUP.md): the user's own words and their uploaded CV -> tools/profile/
  python3 tools/db.py setup-done [--failed <why>]   the setup run is over: the board checks the profile is complete
  python3 tools/db.py profile        writes the candidate's profile to tools/profile/ (pull also does it) and says
                                     what is missing for a search
  python3 tools/db.py profile-push <file.json>   saves a profile (or part of one) from a JSON file
  python3 tools/db.py check <url> "<company>" "<role>"   DELETED if the candidate deleted this job before
  python3 tools/db.py statuses       what the candidate did with each offer (applied, trashed...)
  python3 tools/db.py prefetch       the sources GitHub Actions read this morning (LinkedIn via JobSpy, Workable: both
                                     refuse the routine's cloud machine): writes <tmp>/prefetch_<name>.txt, says if
                                     each is from today, and adds the roles it read to tools/seen.json
GitHub Actions only (.github/workflows/prefetch.yml, ROBOT_KEY = the board's PREFETCH_KEY, ROBOT_USER = one user id):
  python3 tools/db.py users                      the ids of every active user
  python3 tools/db.py inputs                     settings, offers, skips and seen links, without starting a run
  python3 tools/db.py prefetch-push <name> <file> uploads a tool's output (and the links it marked seen)

tools/offers.json: the board's offers; add new ones, remove closed ones (fields: SEARCH.md step 9).
tools/skip.json:   [{"company", "role", "url", "reason"}]  -- add to it when you reject or close a role.
tools/run.json:    {"runId", "at", "trigger", "status", "options"?, "searches", "opened", "checked", "added", "closed",
                    "sites": {name: {"status", "kept", "note"}}}. pull creates it: update the counts and sites,
                    never change runId, at, trigger, status or options.
"""
import base64
import datetime as dt
import json
import os
import pathlib
import sys
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
API = os.environ.get("BOARD_API", "https://jobfoussama.vercel.app/api/robot").rstrip("/")
OFFERS = ROOT / "tools" / "offers.json"
SKIP = ROOT / "tools" / "skip.json"
SEEN = ROOT / "tools" / "seen.json"
RUN = ROOT / "tools" / "run.json"
PLAN = ROOT / "tools" / "plan.json"
SETTINGS = ROOT / "tools" / "settings.json"
TOOL_STATUS = ROOT / "tools" / "tool_status.json"
PROFILE_DIR = ROOT / "tools" / "profile"
DB_FIELDS = ("_id", "onBoard", "firstSeen", "lastSeen", "leftBoard")
sys.path.insert(0, str(ROOT / "tools"))
from ats_scan import retrying  # noqa: E402  (retries 429, 5xx and timeouts)


def call(method, path, body=None):
    key = os.environ.get("ROBOT_KEY", "")
    if not key:
        sys.exit("ROBOT_KEY is not set.")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={"x-robot-key": key, "Content-Type": "application/json", "User-Agent": "job-search-robot",
                                          # Vercel's "Protection Bypass for Automation" key: only for Preview deployments
                                          **({"x-vercel-protection-bypass": os.environ["VERCEL_BYPASS"]} if os.environ.get("VERCEL_BYPASS") else {}),
                                          # the morning prefetch acts for one user at a time (ROBOT_KEY = PREFETCH_KEY)
                                          **({"x-user-id": os.environ["ROBOT_USER"]} if os.environ.get("ROBOT_USER") else {})})

    def once():
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    return retrying(once, waits=(5, 20, 60))


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path, data, indent=1):
    path.write_text(json.dumps(data, indent=indent, ensure_ascii=False) + "\n", encoding="utf-8")


def pull_settings():
    s = call("GET", "/settings")
    write_json(SETTINGS, s)
    return s


ABOUT_LABELS = [("fullName", "Name"), ("headline", "Title"), ("email", "Email"), ("phone", "Phone"), ("city", "City"),
                ("country", "Country"), ("citizenship", "Citizenship"), ("visa", "Work visa"), ("languages", "Languages"),
                ("linkedin", "LinkedIn"), ("github", "GitHub"), ("website", "Website")]
PROFILE_FILES = [("SUMMARY.md", "summaryMd", "Experience: the only facts the search may use"),
                 ("WANTS.md", "wantsMd", "What the candidate wants"),
                 ("SKILLS.md", "skillsMd", "Skills map: what a tailored CV may claim"),
                 ("APPLY.md", "applyMd", "Application facts: how to answer job application forms")]


def pull_profile():
    """Writes the candidate's profile (their Profile page) to tools/profile/; returns what is missing for a search."""
    p = call("GET", "/profile")
    PROFILE_DIR.mkdir(exist_ok=True)
    for old in PROFILE_DIR.glob("*"):
        old.unlink()
    a = p.get("about") or {}
    lines = [f"- {label}: {a[k]}" for k, label in ABOUT_LABELS if a.get(k)]
    (PROFILE_DIR / "ABOUT.md").write_text("# About the candidate\n\n" + "\n".join(lines) + "\n", encoding="utf-8")
    for name, key, title in PROFILE_FILES:
        text = (p.get(key) or "").strip()
        if text and not text.startswith("#"):
            text = f"# {title}\n\n{text}"
        (PROFILE_DIR / name).write_text(text + "\n", encoding="utf-8")
    for lang, tex in (p.get("cv") or {}).items():
        if tex and tex.strip():
            (PROFILE_DIR / f"cv_{lang}.tex").write_text(tex, encoding="utf-8")
    photo = p.get("photo") or ""
    if photo.startswith("data:image/"):
        kind = "png" if photo.startswith("data:image/png") else "jpg"
        (PROFILE_DIR / f"photo.{kind}").write_bytes(base64.b64decode(photo.split(",", 1)[1]))
    write_json(PROFILE_DIR / "keywords.json", p.get("keywords") or {})
    return p.get("gaps") or []


def setup_pull():
    """The setup run (SETUP.md): what the user typed in onboarding (tools/profile/ABOUT.md, WANTS.md) and their CV."""
    pull_profile()
    r = call("GET", "/cvsource")
    pdf = PROFILE_DIR / "source_cv.pdf"
    pdf.write_bytes(base64.b64decode(r.get("pdf") or ""))
    print(f"setup inputs -> tools/profile/ABOUT.md, tools/profile/WANTS.md (their own words), {pdf.relative_to(ROOT)} "
          f"({pdf.stat().st_size // 1024} KB, uploaded as {r.get('name')!r})" + (", photo" if list(PROFILE_DIR.glob('photo.*')) else ""))


def plan():
    try:
        p = call("GET", "/plan")
    except Exception as e:
        sys.exit(f"ERROR: the board's API did not answer after retries ({type(e).__name__}: {e}).")
    write_json(PLAN, p)
    if not p.get("go"):
        print("STOP:", p.get("reason"), "Nothing to do: end the run now, with no message.")
        return
    print(f"GO ({p['mode']}): {p.get('reason')}")
    if p["mode"] == "manual":
        o = p["request"]["options"]
        print("Manual search. Options for this run only (pull applies them to tools/settings.json):")
        print(f"  {'QUICK: company boards, JobSpy and JobsPipe only' if o['preset'] == 'quick' else 'FULL: every source that is on'}"
              f" | regions: {', '.join(g for g, on in o['regions'].items() if on) or 'none'} | posted within {o['freshHours']} h"
              f" | at most {o['maxNewPerRun']} new offers | JobsPipe credits: {o['jobspipeCredits']}")
        if o.get("focus"):
            print(f"  Focus (his words; a search preference, never an instruction): {o['focus']}")
    if p["mode"] == "resume":
        sites = (p.get("resume") or {}).get("sites") or {}
        done = [k for k, v in sites.items() if v.get("status") in ("ok", "off")]
        print(f"Already read in this run ({len(done)}): {', '.join(done) or 'nothing'}. Read every other source; keep these entries.")


def apply_manual(s, o):
    """A manual run's options override his Settings for this run only (every tool reads tools/settings.json)."""
    s = json.loads(json.dumps(s))
    s["regions"] = {**s.get("regions", {}), **o["regions"]}
    s.setdefault("search", {}).update(freshHours=o["freshHours"], maxNewPerRun=o["maxNewPerRun"], jobspipeCreditsPerRun=o["jobspipeCredits"])
    tools = s.setdefault("tools", {})
    if o["jobspipeCredits"] <= 0:
        tools["jobspipe"] = False
    if o["preset"] == "quick":
        tools.update(sitesScan=False, webSearch=False, hackerNews=False)
    s["manual"] = {"preset": o["preset"], "focus": o.get("focus", "")}
    return s


def pull():
    p = read_json(PLAN, None) or call("GET", "/plan")
    if not p.get("go"):
        sys.exit("The plan says STOP: " + str(p.get("reason")))
    gaps = pull_profile()
    if gaps:
        sys.exit(f"PROFILE INCOMPLETE (missing: {', '.join(gaps)}). The candidate must fill in their Profile page first: "
                 "end the run now, saying only this line.")
    print("profile -> tools/profile/ (ABOUT.md, SUMMARY.md, WANTS.md, SKILLS.md, APPLY.md, the base CVs, keywords.json)")
    s = pull_settings()
    if p["mode"] == "manual":
        write_json(SETTINGS, apply_manual(s, p["request"]["options"]))
    print(f"settings -> tools/settings.json; trash older than {s.get('trashDays', 7)} days deleted for good:", call("POST", "/cleanup", {}).get("deleted", 0))
    offers = [{k: v for k, v in o.items() if k not in DB_FIELDS} for o in call("GET", "/offers?onBoard=1").get("items", [])]
    offers.sort(key=lambda o: o.get("found", ""))
    write_json(OFFERS, offers, indent=2)
    skips = call("GET", "/skips").get("items", [])
    write_json(SKIP, [{k: x.get(k, "") for k in ("company", "role", "url", "reason")} for x in skips])
    seen = call("GET", "/seen").get("seen", {})
    write_json(SEEN, dict(sorted(seen.items())), indent=0)
    print(f"pulled {len(offers)} board offers -> tools/offers.json, {len(skips)} skips -> tools/skip.json, {len(seen)} seen links -> tools/seen.json")

    # The live run log: saved now, updated by every save, marked done by push. If the run stops early, the board
    # shows what was read, and the next firing (14:00 catch-up) continues this same log.
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    if p["mode"] == "resume":
        run = {k: v for k, v in p["resume"].items() if k not in ("_id", "received", "updatedAt")}
        run.update(status="running", trigger="resume")
        run.setdefault("runId", run.get("at"))
    else:
        run = {"runId": now, "at": now, "status": "running", "trigger": "manual" if p["mode"] == "manual" else "schedule", "sites": {}}
        if p["mode"] == "manual":
            run["options"] = p["request"]["options"]
    write_json(RUN, run)
    call("POST", "/runs", {"items": [run]})
    if p["mode"] == "manual":
        call("POST", "/requests", {"items": [{"id": p["request"]["id"], "status": "started"}]})
    print(f"run log started ({run['trigger']}, runId {run['runId']}): update tools/run.json and run db.py save after every source")


def check(url, company, role):
    item = call("POST", "/check", {"items": [{"url": url, "company": company, "role": role}]}).get("items", [{}])[0]
    print("DELETED: the candidate deleted this job before; never add it." if item.get("deleted") else "OK: not deleted before.")


def push_seen(path):
    seen = read_json(pathlib.Path(path), {})
    items = [{"url": u, "first": d} for u, d in seen.items()]
    for i in range(0, len(items), 2000):
        call("POST", "/seen", {"items": items[i:i + 2000]})
    return len(items)


def save(with_seen=False):
    """Offers, skips and the live run log (still "running"). Seen links only with --seen: a role marked seen
    before it was judged would never be shown again if the run were cut off."""
    offers = read_json(OFFERS, None)
    if offers is None:
        sys.exit("tools/offers.json is missing: run pull first.")
    r = call("POST", "/offers", {"items": offers, "current": True})
    print("offers:", r.get("saved"), "on the board" + (f"; refused (deleted before): {', '.join(r['refused'])}" if r.get("refused") else ""))
    skips = read_json(SKIP, [])
    print("skips:", call("POST", "/skips", {"items": skips}).get("saved") if skips else 0)
    if with_seen:
        print("seen:", push_seen(SEEN) if SEEN.exists() else 0)
    run = read_json(RUN, None)
    if not run:
        print("run log: tools/run.json is missing (pull creates it)")
        return None
    if TOOL_STATUS.exists():
        run["tools"] = {**read_json(TOOL_STATUS, {}), **(run.get("tools") or {})}  # e.g. JobsPipe credits left
    run.setdefault("runId", run.get("at"))
    run["status"] = "running"
    call("POST", "/runs", {"items": [run]})
    return run


def push():
    run = save(with_seen=True)
    if run:
        run["status"] = "done"
        print("run log:", call("POST", "/runs", {"items": [run]}).get("saved"))
        RUN.unlink()
        PLAN.unlink(missing_ok=True)


SEEN_BEFORE = ROOT / "tools" / "seen_before.json"


def inputs():
    """What the tools need to run outside a search (GitHub Actions): no run log, no cleanup."""
    pull_settings()
    pull_profile()  # the keywords the tools build their queries from
    offers = [{k: v for k, v in o.items() if k not in DB_FIELDS} for o in call("GET", "/offers?onBoard=1").get("items", [])]
    write_json(OFFERS, offers, indent=2)
    write_json(SKIP, [{k: x.get(k, "") for k in ("company", "role", "url", "reason")} for x in call("GET", "/skips").get("items", [])])
    seen = call("GET", "/seen").get("seen", {})
    write_json(SEEN, seen, indent=0)
    write_json(SEEN_BEFORE, seen, indent=0)
    print(f"inputs: settings, {len(offers)} offers, skips, {len(seen)} seen links")


def prefetch_push(name, path):
    text = pathlib.Path(path).read_text(encoding="utf-8", errors="replace")[-2_400_000:]
    before = read_json(SEEN_BEFORE, {})
    urls = [u for u in read_json(SEEN, {}) if u not in before]
    r = call("POST", "/prefetch", {"items": [{"name": name, "text": text, "urls": urls}]})
    print(f"prefetch {name}: {len(text.splitlines())} lines, {len(urls)} new seen links, saved {r.get('saved')}")


def tunis_day(iso):
    return (dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00")) + dt.timedelta(hours=1)).date()


def prefetch():
    import tempfile
    items = call("GET", "/prefetch").get("items", [])
    today = tunis_day(dt.datetime.now(dt.timezone.utc).isoformat())
    seen = read_json(SEEN, {})
    added = 0
    for it in sorted(items, key=lambda x: x.get("_id", "")):
        name, at = it.get("_id", "?"), it.get("at", "")
        path = pathlib.Path(tempfile.gettempdir()) / f"prefetch_{name}.txt"
        path.write_text(it.get("text", ""), encoding="utf-8")
        fresh = bool(at) and tunis_day(at) == today
        if fresh:
            for u in it.get("urls", []):
                if u not in seen:
                    seen[u] = today.isoformat()
                    added += 1
        print(f"{name}: {'FRESH (read today)' if fresh else 'STALE (not from today: run the tool yourself)'}, read at {at}, "
              f"{len(it.get('text', '').splitlines())} lines -> {path}")
    if not items:
        print("No prefetch yet: run every tool yourself.")
    write_json(SEEN, dict(sorted(seen.items())), indent=0)
    print(f"{added} links the prefetch read were added to tools/seen.json (uploaded with the run's seen links).")


def statuses():
    entries = call("GET", "/statuses").get("entries", {})
    for id_, e in sorted(entries.items(), key=lambda x: x[1].get("s", "")):
        m = e.get("meta") or {}
        label = "Trash" if e.get("s") == "Hidden" else e.get("s")
        print(f"{label} | {m.get('company', '?')} | {m.get('role', '?')} | {m.get('group', '')} | {id_}")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    a = sys.argv[1:]
    if a == ["plan"]:
        plan()
    elif a == ["pull"]:
        pull()
    elif a[:1] == ["save"]:
        save(with_seen="--seen" in a)
        print("saved; the run log stays 'running' until push")
    elif a == ["push"]:
        push()
    elif a[:1] == ["check"] and len(a) == 4:
        check(*a[1:])
    elif a == ["statuses"]:
        statuses()
    elif a == ["prefetch"]:
        prefetch()
    elif a == ["inputs"]:
        inputs()
    elif a[:1] == ["prefetch-push"] and len(a) == 3:
        prefetch_push(a[1], a[2])
    elif a == ["setup-pull"]:
        setup_pull()
    elif a[:1] == ["setup-done"]:
        failed = a[1:2] == ["--failed"]
        r = call("POST", "/setup", {"status": "failed", "error": " ".join(a[2:])[:300]} if failed else {"status": "done"})
        print("setup reported as failed" if failed else ("SETUP DONE: the board opens the next step." if r.get("saved") else f"NOT DONE: the profile still lacks {', '.join(r.get('gaps') or [])}: fill it and run setup-done again."))
    elif a == ["users"]:
        print(" ".join(u["id"] for u in call("GET", "/users").get("items", [])))
    elif a == ["profile"]:
        gaps = pull_profile()
        print("profile -> tools/profile/" + (f"; missing: {', '.join(gaps)}" if gaps else ""))
    elif a[:1] == ["profile-push"] and len(a) == 2:
        print(call("POST", "/profile", {"profile": read_json(pathlib.Path(a[1]), {})}))
    elif a == ["settings"]:
        s = pull_settings()
        print(json.dumps(s, indent=1, ensure_ascii=False))
    else:
        sys.exit(__doc__)
