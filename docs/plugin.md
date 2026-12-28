# Plugin mode (Claude Code and Codex)

The pipeline in `agents/`, `skills/` and `bin/` installs as a plugin. The same files also run
from a clone. Install commands are in the [README](../README.md#plugin-claude-code-and-codex).

## What gets installed

| Part | Claude Code | Codex |
|------|-------------|-------|
| Skills `setup`, `recruit`, `outreach` | `/job-hunt-agent:setup` and so on | listed under `/skills`; mention one with `$` |
| Roles Scout, Matcher, Applier, Tracker | subagents `job-hunt-agent:scout` and so on | no packaged agents; the recruit skill starts a subagent per role from `agents/*.md`, or runs the four in sequence |
| Scripts in `bin/` | called by path from the skills | same |

Manifests: `.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json` for Claude Code,
`plugin.json` and `.agents/plugins/marketplace.json` for Codex. The skill and role text is
shared; nothing is forked per tool.

## Where your data lives

Every mode uses one data folder holding `config/`, `state/` and `applications/`.
`bin/datadir.py` picks it, in this order:

1. `JOBHUNT_DATA_DIR`, if the environment variable is set.
2. The clone layout: if `config/preferences.yaml` sits beside `bin/`, the data folder is the
   clone itself. This is how a clone has always worked.
3. Otherwise `job-hunt/` in the folder you run from.

`python3 bin/datadir.py` prints the folder and which rule picked it. `--init` creates it:
config copied from `config/*.example.yaml`, empty trackers and the resume-tailoring spec under
`applications/`, and a `.gitignore` containing `*` so none of it can be committed by accident.
It never overwrites a file.

Rules 1 and 3 refuse a folder inside the installed plugin. A plugin update replaces that
folder, so nothing of yours is kept there.

Relative paths inside the config files (`tracker_path`, `resume.work_dir` and the rest)
resolve against the data folder. Absolute and `~` paths work as before.

The desktop app is separate: it keeps its own database under `JOBHUNT_HOME` and does not read
this folder.

## What it can do

- Poll public listing repos, listing pages and company job boards, filter them with your
  rules, and remember what it has already shown you.
- Score each new role against your profile and say why.
- Tailor a resume from your own material and draft answers to application questions.
- Notice recruiter replies and leave unsent email drafts, when the session has an email connector.

## What it cannot do

- Fill or submit an application form, create an account, type a password, or solve a
  CAPTCHA. It stages the package with every answer written out and hands the rest to you.
- Send email or messages. Drafts only.
- Invent experience. Resume lines and answers come from your resume and notes.
- Run on a schedule by itself. Use your tool's own scheduler if you want a daily run.
- Read mail without an email connector. That step is skipped and listed in the report.
- Install its own dependencies unasked. The scripts need Python 3.9 or later with `pyyaml`
  (and `certifi` on Python builds that ship no CA bundle); the setup skill asks first.
- Look outside the US and Canada. The location filters only know those.
- Install on claude.ai or Cowork (they refuse plugins with a `bin/` folder) or in the Codex
  IDE extension (it has no plugin support).
