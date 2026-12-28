---
name: recruit
description: Run the recruiting pipeline end to end (scout -> match -> apply -> track) and produce the daily report. Use when the user says "check for new roles", "run recruit", or on the daily schedule. Stops at a review gate; never submits an application.
---

# recruit — recruiting pipeline orchestrator

Coordinates four roles: Scout, Matcher, Applier, Tracker. Nothing is ever submitted
automatically — the Applier stages a package and stops for review.

## Paths
- `<root>` is `${CLAUDE_PLUGIN_ROOT}`. If that still shows a dollar-brace placeholder (a clone,
  or Codex), it is the folder two levels above this SKILL.md, or the current folder if that
  one has no `bin/datadir.py`. It holds `agents/`, `bin/` and `skills/`. `<scripts>` is
  `<root>/bin`.
- `<data>` is the data folder. Run `python3 <scripts>/datadir.py` from the user's project
  folder and use the `data` path it prints. State lives in `<data>/state/`, personal
  config in `<data>/config/*.yaml`, packages in `<data>/applications/`. If `ready` is
  false, run the setup skill first, then continue. How the folder is chosen:
  `<root>/docs/plugin.md`.

## How the roles run
- **Claude Code with the plugin installed:** delegate each stage to its subagent
  (`job-hunt-agent:scout`, `job-hunt-agent:matcher`, `job-hunt-agent:applier`,
  `job-hunt-agent:tracker`), one at a time, in the order below. Give each one `<scripts>`,
  `<data>`, the mode, and the previous stage's output.
- **Anywhere else (Codex, or a clone without the plugin):** the role files are
  `<root>/agents/scout.md`, `matcher.md`, `applier.md` and `tracker.md`. If you can start
  subagents, start one per stage and tell it to follow that file. Otherwise read each file
  and do the roles yourself in sequence, finishing one before starting the next.

## Flow
1. **Scout** — `agents/scout.md`. Poll sources, diff, filter, queue new roles.
2. **Matcher** — `agents/matcher.md`. Score each new role 0-100, pick a resume category,
   flag ineligible. Bucket by the thresholds in `<data>/config/scoring.yaml`.
3. **Applier** — `agents/applier.md`. For `auto_draft` roles: resolve link, tailor resume
   (via the standing tailoring spec), draft answers, stage under `<data>/applications/`.
   The Applier does not open or fill the form. Hand off for accounts/CAPTCHAs.
4. **Tracker** — `agents/tracker.md`. Update the board, record recruiter replies, update
   pattern stats. The Tracker has no email tool: if this session has an email connector,
   search it yourself first, read-only, for recruiter messages tied to applied companies
   and pass what you find to the Tracker. Never reply or send. With no connector, tell the
   Tracker reply detection is skipped.

## Review gate
After the Applier, list every staged package with its folder, resolved URL and anything
that needs the user (account to create, CAPTCHA, eligibility doubt), then stop. The user
reads the package and submits it themselves. Record "Applied" only after they say they did.

## Output — the daily report
```
Recruiting — <date>
  Scanned N · passed filters M · NEW k
  Auto-drafted (awaiting your review): <company/role @ score> ...
  Review manually (55-69): ...
  Ineligible (gated): <company/role — gate> ...
  Recruiter activity: <replies / OA deadlines>
  Patterns: <most common ATS / question / etc.>
  Action needed from you: <accounts to create / packages to review + submit>
```

## Modes
The argument after the skill name picks the mode.
- (none) — full run + report.
- `scan` — Scout + Matcher only (no drafting).
- `scan past day|week|N days` — time-windowed scan via the listing Age column
  (`poll-repo.py --max-age-days N --ignore-seen`), then score. Use for ad-hoc "what's new
  in the last day" requests.
- `apply <company>` — draft a package for one specific queued role.

## Invariants
- Never submit an application. Never create accounts or type passwords. Never solve CAPTCHAs.
- Never check "Applied" in the tracker without explicit user confirmation.
- Only credit real experience; delegate all resume tailoring to the spec. Never invent experience.
- Nothing leaves the machine without the user's review. Emails are unsent drafts only.
- User files go under `<data>` only, never inside `<root>` unless `datadir.py` reports
  mode `legacy`.
