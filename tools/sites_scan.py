"""Read every job site in data/sites.json in one go and list job links whose title fits.

Uses normal browser headers (many sites refuse bare scripts but serve any browser).
Sites that still refuse (Bayt, GulfTalent, Seek: bot protection) are reported as
blocked; never try to get around that, use web search or JobSpy for them instead.

usage: python3 tools/sites_scan.py [group,...]
Prints, per site: status (read / blocked <code> / no feed), number of links, then
the fitting titles and links. LinkedIn feeds are skipped (tools/jobspy_search.py
covers them).
"""
import html
import json
import pathlib
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from ats_scan import PERMANENT, TITLE_BAD, board_urls, load_seen, mark_seen, retrying  # noqa: E402
import settings  # noqa: E402
import candidate  # noqa: E402
import time  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,application/xml,application/json;q=0.9,*/*;q=0.8",
      "Accept-Language": "en-US,en;q=0.9,fr;q=0.8"}
FIT = re.compile(candidate.words(candidate.KW["titleWords"] + candidate.KW["stackWords"], "fit", tail="").pattern, re.I)
JOBISH = re.compile(r"/(job|jobs|emploi|offre|offres|career|careers|position|vacanc|o)/|/job-|jobs/view|/remote-jobs/|/viewjob|/offres-emploi/\d+|berlinstartupjobs\.com/engineering/[^/]+/", re.I)
# Keywords tried in each site's search (at most 15: each one is a request per site).
KEYWORDS = list(dict.fromkeys(t.replace(" ", "-") for t in candidate.KW["searchTerms"]))[:14] + ["developpeur"]


def sites():
    return json.loads((ROOT / "data" / "sites.json").read_text(encoding="utf-8"))


def fetch(url):
    def once():
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
            return r.read(), r.headers.get("Content-Type", "")
    raw, ctype = retrying(once, waits=(5, 30, 90))
    charset = (re.search(r"charset=([\w-]+)", ctype) or re.search(rb'encoding="([\w-]+)"', raw[:200]) or [None, "utf-8"])[1]
    charset = charset.decode() if isinstance(charset, bytes) else charset
    return raw.decode(charset, "replace"), ctype


def items_from(body, ctype, base):
    """(title, url) pairs from JSON APIs, RSS feeds or HTML pages."""
    out = []
    s = body.lstrip()
    if s.startswith("{") or s.startswith("["):
        data = json.loads(s)
        rows = data if isinstance(data, list) else data.get("data") or data.get("jobs") or data.get("results") or []
        for j in rows if isinstance(rows, list) else []:
            if not isinstance(j, dict):
                continue
            title = j.get("title") or j.get("position") or j.get("name") or ""
            link = j.get("url") or j.get("applicationLink") or j.get("apply_url") or j.get("link") or ""
            company = j.get("company_name") or j.get("company") or j.get("companyName") or ""
            if isinstance(company, dict):
                company = company.get("name", "")
            loc = j.get("location") or j.get("candidate_required_location") or ", ".join(j.get("locationRestrictions") or []) if isinstance(j.get("locationRestrictions"), list) else j.get("location") or j.get("candidate_required_location") or ""
            if title and link:
                out.append((f"{title} | {company} | {loc}".strip(" |"), link))
        return out
    if "<rss" in s[:500] or "<feed" in s[:500]:
        root = ET.fromstring(re.sub(r"^<\?xml[^>]*\?>", "", s).encode("utf-8"))
        for it in root.iter("item"):
            out.append((html.unescape(it.findtext("title", "")), it.findtext("link", "")))
        return out
    for href, inner in re.findall(r'<a\b[^>]*?href="([^"#]+)"[^>]*>(.*?)</a>', body, re.S | re.I):
        text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", inner))).strip()
        url = urllib.parse.urljoin(base, html.unescape(href))
        if 8 <= len(text) <= 160 and JOBISH.search(url) and "searchId=" not in url:
            out.append((text, url))
    return out


def scan_site(group, site):
    """Returns (status line, found links dict, temporary failure?)."""
    feeds = [site[k] for k in ("feed", "feed2") if site.get(k)]
    if not feeds:
        return "no feed (cover it with web search)", {}, False
    if "{cc}" in feeds[0]:
        return "LinkedIn (use tools/jobspy_search.py)", {}, False
    urls = []
    for f in feeds:
        urls += [f.replace("{q}", q) for q in KEYWORDS if q != "developpeur" or group == "tunisia"] if "{q}" in f else [f]
    found, errors = {}, []
    for u in urls:
        try:
            body, ctype = fetch(u)
            for title, link in items_from(body, ctype, u):
                if FIT.search(title) and not TITLE_BAD.search(title.split("|")[0]):
                    found.setdefault(link, title)
        except Exception as e:
            errors.append(getattr(e, "code", None) or type(e).__name__)
    if len(errors) < len(urls):
        extra = f" ({len(errors)} of {len(urls)} pages failed)" if errors else ""
        return f"read, {len(found)} fitting links{extra}", found, False
    permanent = all(c in PERMANENT for c in errors)
    why = ", ".join(sorted(set(map(str, errors))))
    return (f"BLOCKED ({why}): use the alternative (JobSpy or WebSearch site:{site['url'].split('/')[2]})" if permanent
            else f"FAILED ({why}) after retries"), found, not permanent


def main():
    candidate.skip_if_not_tech("The job-site scan (data/sites.json: software job sites)")
    if not settings.tool_on("sitesScan"):
        print("Job sites are switched off in Settings.")
        return
    groups = sys.argv[1].split(",") if len(sys.argv) > 1 else None
    results, retry = {}, []
    for g in sites():
        if groups and g["group"] not in groups:
            continue
        for site in g["sites"]:
            if not settings.region_on(g["group"]) or not settings.site_on(site["name"]):
                results[(g["group"], site["name"])] = ("off in Settings (skip it; coverage: \"off\")", {})
                continue
            line, found, temporary = scan_site(g["group"], site)
            results[(g["group"], site["name"])] = (line, found)
            if temporary:
                retry.append((g["group"], site))
    if retry:  # a good job can be on the site that failed: wait, then try again
        print(f"{len(retry)} site(s) failed for a temporary reason; waiting 2 minutes and trying again...", flush=True)
        time.sleep(120)
        for group, site in retry:
            line, found, _ = scan_site(group, site)
            results[(group, site["name"])] = (line + " (second pass)", found)
    # Links listed in an earlier run were judged then: only NEW ones are printed (tools/seen.json).
    seen, board = load_seen() or {}, board_urls()
    last, listed = None, []
    for (group, name), (line, found) in results.items():
        if group != last:
            print(f"\n## {group}")
            last = group
        new = {link: title for link, title in found.items() if link not in seen and link not in board}
        print(f"- {name}: {line}" + (f"; {len(new)} NEW" if found else ""))
        for link, title in list(new.items())[:30]:
            print(f"    {title[:140]} | {link}")
        listed += list(new)[:30]
    mark_seen(listed)  # uploaded only with `db.py save --seen`, after the routine judged them


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        sys.exit(__doc__)
    main()
