# jobsearch-agent

The daily job search behind [jobFoussama](https://jobfoussama.vercel.app): code only, no personal data.

It works for any profession: software profiles use every source; for another sector (pharmacy, healthcare,
finance...) the sources made for software jobs switch themselves off and LinkedIn, Indeed, JobsPipe and web searches
on the sector's own job sites and employers carry the search (SEARCH.md section 4b).

Each user of the board runs it from their own Claude account, as a scheduled routine on a fork of this repository.
The routine follows [SEARCH.md](SEARCH.md). Everything it needs about the user (profile, CV, skills, settings, the
board's offers) comes from the board through the robot API, with that user's robot key; everything it finds (offers,
tailored CVs, the run log) goes back there. Nothing a run produces is committed.

| Path | What |
|---|---|
| `SEARCH.md` | The routine's instructions (the daily search) |
| `SETUP.md` | The first run after onboarding: builds the user's profile from their uploaded CV |
| `templates/cv_template.tex` | The one-page LaTeX CV the setup run fills in |
| `tools/db.py` | The board's robot API: plan, pull (writes `tools/profile/` and the working files), save, push |
| `tools/candidate.py` | The user's search keywords (Profile > Keywords), turned into every tool's title filters and queries |
| `tools/cv.py` | Compiles a tailored CV (tectonic or pdflatex) and uploads it to the board |
| `tools/ats_scan.py` | Company boards on 12 hiring systems, Hacker News, sponsor registers, `alive` checks |
| `tools/jobspy_search.py` | LinkedIn, Indeed, Bayt through JobSpy |
| `tools/jobspipe_search.py` | JobsPipe (visa-sponsoring roles, the user's own key) |
| `tools/sites_scan.py` | The job sites in `data/sites.json` |
| `tools/companies*.txt` | The company lists (`companies_openjobs.txt`: 710 companies from [OpenJobs](https://github.com/outscal/OpenJobs), MIT) |
| `.github/workflows/prefetch.yml` | Every morning, LinkedIn and Workable for every user (they refuse the routine's machine) |

## Using it (for a new user)

The board's onboarding walks you through it: create a Claude account, connect GitHub on claude.ai, fork this
repository, create the routine with the prompt the board shows you (it holds your robot key), add its API trigger.

Based on Moanes Ben Brahim's job board, with his agreement.
