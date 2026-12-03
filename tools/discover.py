"""Find product companies that can sponsor a work visa AND have a job board the daily scan can read.

Run it by hand about once a month (not in the daily search): it reads ~10,000 boards and takes 5 to 15 minutes.

  python3 tools/discover.py            writes tools/companies_sponsors.txt (read by `ats_scan.py scan`)
  python3 tools/discover.py --dry-run  prints what it would write

How:
1. The LastRound AI ATS company directory (CC-BY-4.0, https://datahub.io/lastroundai-hiring-data): company name and
   board slug of ~10,000 Greenhouse, Lever and Ashby boards.
2. Kept when the name is on the UK register of licensed visa sponsors or the Dutch IND register of recognised
   sponsors (both official), or on the community lists of companies that sponsor visas or relocation (GitHub).
3. Kept when its board answers and lists at least one role whose title fits his whole stack (ats_scan TITLE_OK /
   TITLE_BAD) in a region he searches (ats_scan place_ok). Agencies, staffing and consultancies are left out.
Companies already in companies.txt or companies_openjobs.txt are skipped.
"""
import concurrent.futures as cf
import csv
import io
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ats_scan import ATS, TITLE_BAD, TITLE_OK, _cached, _norm, companies, nl_register, place_ok, uk_register  # noqa: E402

OUT = HERE / "companies_sponsors.txt"
DIRECTORY = "https://datahub.io/lastroundai-hiring-data/lastroundai-hiring-data/_r/-/ats-directory/lastroundai-ats-company-directory-2026-08.csv"
COMMUNITY = {  # READMEs listing companies known to sponsor visas or relocation (names only are used)
    "community list (shubheksha)": "https://raw.githubusercontent.com/shubheksha/companies-sponsoring-visas/master/README.md",
    "community list (orgs-sponsoring-relocation)": "https://raw.githubusercontent.com/kaf-lamed-beyt/orgs-sponsoring-relocation/master/README.md",
}
NOT_PRODUCT = re.compile(r"recruit|staffing|talent|headhunt|consult|outsourc|agency|solutions ltd|services ltd|\bit services\b|nearshore|offshore|"
                         r"\b(valtech|wpp|reaktor|accenture|capgemini|deloitte|thoughtworks|epam|globant|endava|publicis|ogilvy|cognizant|infosys|wipro|tcs)\b", re.I)


def key(name):
    return " ".join(_norm(name))


def register_keys():
    """normalised company name -> where it was found."""
    out = {}
    lines, file_name = uk_register()
    for row in csv.reader(io.StringIO("\n".join(lines))):
        if row and key(row[0]):
            out.setdefault(key(row[0]), "UK sponsor")
    for name in nl_register():
        k = key(name)
        if k:
            out[k] = "UK and NL sponsor" if out.get(k) == "UK sponsor" else out.get(k, "NL sponsor")
    for label, url in COMMUNITY.items():
        try:
            text = _cached("community_" + re.sub(r"\W+", "_", label) + ".md", url)
        except Exception as e:  # a list that moved is not worth failing the run for
            print(f"{label}: not read ({type(e).__name__})", file=sys.stderr)
            continue
        # names are link texts or the first cell of table rows: "[Acme](...)" / "| Acme |"
        for name in re.findall(r"\[([^\]]{2,60})\]\(http", text) + re.findall(r"^\|\s*([^|]{2,60}?)\s*\|", text, re.M):
            k = key(name)
            if k and k not in out:
                out[k] = label
    return out


def probe(item):
    """(item, number of fitting roles in his regions) or (item, None) when the board does not answer."""
    slug, ats, _name, _why = item
    try:
        jobs = ATS[ats](slug)
    except Exception:
        return item, None
    fits = [j for j in jobs if TITLE_OK.search(j["title"]) and not TITLE_BAD.search(j["title"]) and place_ok(j["loc"])]
    return item, len(fits)


def main(dry_run=False):
    rows = list(csv.DictReader(io.StringIO(_cached("lastround_ats_directory.csv", DIRECTORY, max_age_h=24 * 30))))
    print(f"directory: {len(rows)} boards")
    known = {(s.lower(), a) for s, a in companies(include_sponsors=False)}  # this file itself is rebuilt from scratch
    reg = register_keys()
    print(f"registers and lists: {len(reg)} company names")
    candidates = []
    for r in rows:
        ats, slug, name = r.get("ats_vendor", ""), r.get("board_slug", ""), r.get("company_name", "")
        why = reg.get(key(name))
        if why and ats in ATS and slug and (slug.lower(), ats) not in known and not NOT_PRODUCT.search(name):
            candidates.append((slug, ats, name, why))
    print(f"on a register or list, not scanned yet: {len(candidates)}; reading their boards...")
    kept = []
    with cf.ThreadPoolExecutor(16) as ex:
        for (slug, ats, name, why), n in ex.map(probe, candidates):
            if n:
                kept.append((slug, ats, name, why, n))
    kept.sort(key=lambda x: (x[3], x[2].lower()))
    print(f"kept {len(kept)} companies with at least one fitting role in his regions")
    lines = ["# Companies that can sponsor a visa (UK/NL official registers, or community sponsor lists) and whose board",
             "# had a fitting role when tools/discover.py last ran. Regenerate with: python3 tools/discover.py",
             "# Company directory: LastRound AI ATS company directory (CC-BY-4.0). Do not edit by hand.", ""]
    lines += [f"{slug}@{ats}  # {name} ({why}; {n} fitting)" for slug, ats, name, why, n in kept]
    if dry_run:
        print("\n".join(lines[:40]))
    else:
        OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"wrote {OUT.name}")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        sys.exit(__doc__)
    main(dry_run="--dry-run" in sys.argv)
