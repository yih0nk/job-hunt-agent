# job-hunt-agent

A recruiting pipeline: scan public job listings, score fit, draft a tailored resume and
application answers, then stop for the user's review. `README.md` covers the desktop app;
`docs/plugin.md` covers plugin mode and where user data lives.

## Running the pipeline from this clone

No plugin install is needed here. Read the skill file and follow it:

- First run: `skills/setup/SKILL.md`
- Scan, score and draft: `skills/recruit/SKILL.md`
- Follow-up email draft for one application: `skills/outreach/SKILL.md`

The four role files are in `agents/` and the scripts in `bin/`. Start a subagent per role
if you can; otherwise do the roles one after another.

## Rules that always hold

- Never submit an application, create an account, type a password, or solve a CAPTCHA.
- Never invent experience. Every resume line and answer traces to the user's own material.
- Nothing leaves the machine without the user's review. Emails are unsent drafts only.
- User data lives in the data folder printed by `python3 bin/datadir.py`. Never commit it.

## Working on the code

- `bin/` scripts use only the standard library plus PyYAML. Run `python3 bin/<script> --help`.
- Tests: `python -m pytest tests -q` (offline).
- Comments and docstrings are one line at most.
