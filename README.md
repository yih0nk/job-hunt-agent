# job-hunt-agent

Finds new roles, scores each one against your background, and drafts a tailored one-page
resume plus application answers. **You review and submit every application yourself.** It never
submits, creates accounts, types passwords, or invents experience.

It comes in two forms that share the same scanner and rules:

- **Desktop app** (`jobhunt/` + `web/` + `desktop/`): a local app with a UI, for anyone. Bring
  your own Anthropic API key, import your resume, and pick where to look.
- **Plugin** (`agents/` + `skills/` + `bin/`): the original multi-agent pipeline, installed
  into Claude Code or OpenAI Codex and run from any folder of yours. It also runs from a clone.

## Desktop app

### What it does

| Step | What happens |
|------|--------------|
| **Scan** | Polls your sources, drops what's obviously out (wrong title, level, location, age, excluded company), and dedups against roles you've already drafted or applied to. |
| **Score** | Fetches the job description and has Claude score fit 0-100 on five weighted parts (role fit, skills, eligibility, level, preferences), each with a one-line reason. Hard gates (work authorization, level, term, location, your dealbreakers) mark a role ineligible. |
| **Draft** | Tailors a one-page resume from your **experience bank** (if it runs long, the lowest-priority bullets are cut until it fits). Every bullet must trace back to a real bullet you wrote; untraceable bullets are discarded in code, not just by prompt. Drafts answers to the posting's real questions where the ATS publishes them (Greenhouse), reusing your saved answers word for word. |
| **Review** | You edit bullets, re-render the PDF, copy answers, open the posting, and submit. Then you mark it *Applied* and track it through interviews on the board. |

Sources: GitHub listing repos (SimplifyJobs, DereC4 and similar, both markdown and HTML tables),
pending-submission issues on those repos, any company's **Greenhouse / Lever / Ashby** board, and
Early Career Radar. You can also paste in any role by hand.

### Run it (from source)

```bash
git clone https://github.com/yih0nk/job-hunt-agent && cd job-hunt-agent
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
npm --prefix web install && npm --prefix web run build
.venv/bin/python -m jobhunt          # opens http://127.0.0.1:<port>/ in your browser
```

Or as a desktop window:

```bash
npm --prefix desktop install
npm --prefix desktop start
```

The first launch walks you through three steps: API key → resume import → search and sources.

### Build the installable app

```bash
.venv/bin/pip install -r requirements-dev.txt
npm --prefix desktop run dist        # web build → PyInstaller backend → electron-builder
```

This produces a `.dmg` (macOS), NSIS installer (Windows), or AppImage (Linux) in
`desktop/dist/`. The Python backend is bundled, so users don't need Python installed. Builds are
unsigned; signing and notarization are up to you.

### Cost

Scoring one role is one Claude call over the job description plus your profile. The profile is
prompt-cached, so a scan that scores many roles pays for it roughly once. Scoring uses Claude
Sonnet 5 by default; drafting a package (two larger calls) uses Claude Opus 5. Both models and the
effort level are adjustable in Settings, which also shows estimated spend today / last 30 days /
all time, and each role shows what it cost.

Settings can also run "find & score" automatically every few hours while the app is open.

### Where your data lives

Your API key is kept in the system keychain (macOS Keychain, Windows Credential Manager, or
Secret Service on Linux), falling back to the app database only where no keychain exists.
Everything else (profile, jobs, packages) is stored in one local folder:
`~/Library/Application Support/JobHuntAgent` on macOS, `%APPDATA%\JobHuntAgent` on Windows,
`~/.local/share/job-hunt-agent` on Linux, or `$JOBHUNT_HOME` if set. The only thing that leaves
your machine is the text sent to Claude for scoring and drafting. The local server binds to
127.0.0.1 and requires a per-launch token, so other websites in your browser can't drive it.

### Develop

```bash
JOBHUNT_TOKEN=dev .venv/bin/python -m jobhunt --port 8765 --no-browser   # API
npm --prefix web run dev                                                   # UI with hot reload, proxies /api
.venv/bin/python -m pytest tests                                           # offline tests (no network, no API spend)
```

Layout:

```
jobhunt/    backend: sources · filters · jd (link resolve + JD/question fetch) · llm · pipeline · resume (Typst) · server
web/        React + Vite UI
desktop/    Electron shell + PyInstaller spec for the bundled backend
tests/      offline tests; the Claude path runs against a mocked HTTP transport
```

## Plugin (Claude Code and Codex)

Four roles run in order, coordinated by the `recruit` skill.

| Role | Job |
|------|-----|
| **Scout** | Poll listing sources, diff against seen and already-applied roles, apply hard filters, queue the new ones |
| **Matcher** | Score each role 0-100 on the rubric in `config/scoring.yaml`, pick a resume category, flag ineligible roles |
| **Applier** | Resolve the real ATS link, tailor the resume via your tailoring spec, draft answers, stop for review |
| **Tracker** | Maintain your board, detect recruiter replies via email, surface cross-application patterns |

A companion `outreach` skill drafts a post-application cold email to a real contact, as an
unsent draft only. The scripts need Python 3.9+ and `pip install pyyaml certifi`.

### Claude Code

```
/plugin marketplace add yih0nk/job-hunt-agent
/plugin install job-hunt-agent@job-hunt-agent
/reload-plugins
```

On Claude Code 2.1.275 or later the first two lines can be one:
`/plugin install job-hunt-agent --marketplace yih0nk/job-hunt-agent`. From a shell, the same
commands are `claude plugin marketplace add ...` and `claude plugin install ...`.

First run, in the folder where you want your job-hunt files:

```
/job-hunt-agent:setup
/job-hunt-agent:recruit scan
```

`setup` creates the data folder and fills in your profile and filters with you. After that:
`/job-hunt-agent:recruit` (full run, stops at the review gate), `/job-hunt-agent:recruit scan
past week`, `/job-hunt-agent:recruit apply <company>`, `/job-hunt-agent:outreach <company>`.

### Codex

```bash
codex plugin marketplace add yih0nk/job-hunt-agent
codex plugin add job-hunt-agent@job-hunt-agent
```

Start a new Codex session in the folder where you want your job-hunt files. Type `$` and pick
`setup`, or say "set up job-hunt-agent". Then pick `recruit` the same way, or say "run recruit".
Codex has no packaged subagents for this plugin, so `recruit` starts one subagent per role
from the shared role files, or runs the four roles in sequence.

### From a clone

```bash
git clone https://github.com/yih0nk/job-hunt-agent && cd job-hunt-agent
pip install pyyaml certifi
cp config/preferences.example.yaml config/preferences.yaml   # selects the clone layout
python3 bin/datadir.py --init                                # copies the other templates
python3 bin/poll-repo.py --max-age-days 7 --ignore-seen      # smoke-test the Scout, records nothing
```

Fill in `config/*.yaml` (all gitignored), then ask Claude Code or Codex to follow
`skills/recruit/SKILL.md`. Set `tracker_path` / `packages_tracker_path` so dedup covers
everything you've already submitted or drafted.

### Where plugin data lives

One data folder holds `config/`, `state/` and `applications/`: `$JOBHUNT_DATA_DIR` if set,
else the clone itself when `config/preferences.yaml` sits beside `bin/`, else `job-hunt/` in
the folder you run from. Nothing of yours is written into the installed plugin. Details, and
what the plugin can and cannot do: [docs/plugin.md](docs/plugin.md).

### Scripts

Time-window scans: `python3 bin/poll-repo.py --max-age-days 7 --ignore-seen` shows everything
posted in the past week without recording it.

Company boards: `python3 bin/poll-companies.py` reads the boards listed in `config/watchlist.yaml`.

Newsletter leads: `bin/mail-leads.py add --list <name> --date YYYY-MM-DD --msg <id> < leads.txt` takes
`Company :: Role :: link :: Location` lines an agent transcribed from job-listing emails, drops any
position the polled feeds already cover, runs the rest through the same filters, and queues what is left.

## What it will not do

Submit applications · create accounts · type or set passwords · solve CAPTCHAs ·
fabricate experience · send email (drafts only) · mark anything "Applied" without you. A human
review gate produces better applications and keeps you out of ATS bot filters.

## License

MIT — see [LICENSE](LICENSE).
