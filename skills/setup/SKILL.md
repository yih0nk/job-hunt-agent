---
name: setup
description: First-run setup for the job-hunt-agent recruiting pipeline. Creates the user's data folder (config copied from the examples, state and applications folders, a .gitignore that keeps personal files out of git) and walks them through profile and preferences. Use when the user installs the plugin, says "set up job hunt", or when the recruit or outreach skill reports the data folder is not ready.
---

# setup — create the data folder and fill in the config

Ends with a working `<data>` folder and one read-only test scan. Changes nothing outside
`<data>` and installs nothing without asking.

## Paths
- `<root>` is `${CLAUDE_PLUGIN_ROOT}`. If that still shows a dollar-brace placeholder (a clone,
  or Codex), it is the folder two levels above this SKILL.md, or the current folder if that
  one has no `bin/datadir.py`. `<scripts>` is `<root>/bin`.
- `<data>` is the data folder. `<root>/docs/plugin.md` states how it is chosen.

## Steps

1. **Check Python.** Run `python3 -c "import yaml, certifi"`. If it fails, tell the user
   the scanner needs PyYAML and certifi and ask before running
   `python3 -m pip install pyyaml certifi`.
2. **Show where the data will live.** From the user's project folder run
   `python3 <scripts>/datadir.py` and tell them the `data` path and `mode`:
   - `default`: a `job-hunt/` folder in the current folder. If they want it somewhere
     else, they set the `JOBHUNT_DATA_DIR` environment variable to that path themselves
     (shell profile, or the `env` block of their Claude Code settings) and start a new
     session. Do not edit their shell profile or settings for them.
   - `env`: the folder named by `JOBHUNT_DATA_DIR`.
   - `legacy`: a clone that already has `config/preferences.yaml`. Leave its layout alone.
   Get a yes before creating anything.
3. **Create it.** Run `python3 <scripts>/datadir.py --init`. It makes `config/`, `state/`
   and `applications/`, copies each `config/*.example.yaml` to `config/*.yaml`, adds the
   resume-tailoring spec and two empty trackers under `applications/`, and writes a
   `.gitignore` that ignores the whole folder. Existing files are never overwritten. Read
   back the `created` list.
4. **Profile** — `<data>/config/profile.yaml`. Ask in small groups and write after each:
   identity and links; work authorization (status, the sponsorship answer and when it
   flips, JD wording that rules them out); education; start date; the email they use to
   sign up on job portals. The self-identification block defaults to "Decline to
   self-identify"; change it only if they ask. If they point you at a resume file, read it
   to pre-fill and confirm each value before saving. Never ask for or store a password,
   a government ID number, or bank details.
5. **Preferences** — `<data>/config/preferences.yaml`. Role types, term and target term,
   locations (the soft `accept` list, or the strict `allowlist` block), companies and
   kinds of employer to exclude, and which listing repos to poll. A listing repo is a
   public GitHub repo whose README holds a table of open roles; fetch the file once to
   confirm the repo, branch and file name before saving them.
6. **Resume.** Ask where their base resume is. Copy it into `<data>/applications/resumes/`,
   or set `profile.resume.work_dir` to the folder it is already in. Open `<data>/applications/RESUME-TAILORING.md` and fill in
   the bracketed parts with them. If they keep notes on projects and past work, set
   `profile.resume.bench` to that folder; it is read, never changed.
7. **Trackers.** If they already keep a list of applications as a markdown table with
   Company and Role columns, point `tracker_path` (preferences) and `free_text.tracker`
   (profile) at it. Otherwise keep the two files `--init` created.
8. **Test scan.** Run `python3 <scripts>/poll-repo.py --max-age-days 7 --ignore-seen`. It
   reads the public listings and records nothing. Show the counts and a few rows, and fix
   the filters with them if the result is empty or far too wide.
9. **Say what happens next.** The recruit skill runs the pipeline; it drafts packages into
   `<data>/applications/` and stops for review; it never fills or submits a form. Reply
   detection and email drafts need an email connector; without one that step is skipped
   and reported.

## Invariants
- Never submit an application, create an account, type a password, or solve a CAPTCHA.
- Never invent experience; the profile and resume hold only what the user confirms.
- Nothing leaves the machine without the user's review. Emails are unsent drafts only.
- User files go under `<data>` only, never inside `<root>` unless the mode is `legacy`.
