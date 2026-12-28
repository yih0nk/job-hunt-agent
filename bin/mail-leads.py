#!/usr/bin/env python3
"""Feed internship leads transcribed from Gmail "Listings" emails into the scan.

The recruit session reads the emails through the Gmail connector (this script has no
mail access) and pipes one lead per line on stdin:

    Company :: Role :: link-or-simplify-uuid :: Location

Link and Location are optional. A bare Simplify UUID becomes
https://simplify.jobs/p/<uuid>; Proofpoint urldefense wrappers and utm_* params are
stripped.

SWEList's digest is generated from the SimplifyJobs repo the scanner already polls, so
most email rows are already covered by the feeds. Each lead is therefore classified:

    in_feed    the position is in a polled GitHub feed table right now, or was queued
               by an earlier scan. The scanner owns it (with location and age); skipped.
    filtered   fails the scanner's hard filters (non-engineering, defense, ...).
    tracked    already in an applications tracker.
    seen       this script already surfaced it from an earlier email.
    aged_out   the email is older than --max-age-days.
    new        email-only lead: appended to state/queue.jsonl for STEP 2.

Usage:
    python3 bin/mail-leads.py seen
    python3 bin/mail-leads.py add --list SWEList --date 2026-10-04 --msg <gmail id> \
        --max-age-days 7 < leads.txt
    (--dry-run classifies without writing any state)
"""
import argparse, datetime as dt, importlib.util, json, re, sys
from pathlib import Path

BIN = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("poll_repo", BIN / "poll-repo.py")
pr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pr)
DATA, STATE = pr.DATA, pr.STATE   # data folder, resolved once in bin/datadir.py

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
URLDEFENSE = re.compile(r"https://urldefense\.com/v3/__(.+?)__;.*$")

def clean_url(u):
    u = (u or "").strip()
    if UUID.match(u):
        return f"https://simplify.jobs/p/{u.lower()}"
    m = URLDEFENSE.match(u)
    if m:
        u = m.group(1)
    u = re.sub(r"[?&]utm_[a-z]+=[^&]*", "", u)
    return u

def parse_leads(text):
    rows = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split("::")]
        if len(parts) < 2 or not parts[0] or not parts[1]:
            continue
        rows.append({"company": parts[0].strip("*: "), "role": parts[1],
                     "url": clean_url(parts[2]) if len(parts) > 2 else "",
                     "location": parts[3] if len(parts) > 3 else ""})
    return rows

def feed_positions(prefs):
    """(company_norm, role_tokens) for every row currently in the polled GitHub tables."""
    pos = []
    for src in prefs["sources"].get("github_repos", []):
        try:
            md = pr.fetch(src["repo"], src.get("branch", "main"), src.get("file", "README.md"))
        except Exception as e:
            print(f"# WARN feed {src['repo']}: {e}", file=sys.stderr)
            continue
        rows = pr.parse_table(md)
        if not rows and "<td" in md:
            rows = pr.parse_html_table(md)
        pos += [(pr._norm_company(r["company"]), pr._norm_role(r["role"])) for r in rows]
    return pos

def queued_positions():
    pos, q = [], STATE / "queue.jsonl"
    if q.exists():
        for line in q.read_text().splitlines():
            try:
                r = json.loads(line)
            except Exception:
                continue
            pos.append((pr._norm_company(r.get("company", "")), pr._norm_role(r.get("role", ""))))
    return pos

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["seen", "add"])
    ap.add_argument("--config", default="config/preferences.yaml")
    ap.add_argument("--list", default="SWEList", help="Which sublabel of --label the email is from.")
    ap.add_argument("--label", default="Listings", help="Mail label the job-listing emails are filed under.")
    ap.add_argument("--date", help="Email date, YYYY-MM-DD (stands in for the posting age).")
    ap.add_argument("--msg", help="Gmail message id; recorded so each email is ingested once.")
    ap.add_argument("--max-age-days", type=float, default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    pr.datadir.require(DATA, pr.MODE)
    STATE.mkdir(exist_ok=True)
    mail_seen_path = STATE / "mail-seen.json"
    mail_seen = json.loads(mail_seen_path.read_text()) if mail_seen_path.exists() else {}

    if args.cmd == "seen":
        print(json.dumps(mail_seen, indent=2))
        return
    if not args.date:
        ap.error("add needs --date")
    if args.msg and args.msg in mail_seen and not args.dry_run:
        print(json.dumps({"already_ingested": args.msg, **mail_seen[args.msg]}))
        return

    prefs = pr.load_yaml(DATA / args.config)
    age_days = float((dt.date.today() - dt.date.fromisoformat(args.date)).days)
    leads = parse_leads(sys.stdin.read())
    source = f"gmail:{args.label}/{args.list}"
    counts = {k: 0 for k in ("in_feed", "filtered", "tracked", "seen", "aged_out", "new")}
    new_rows = []

    if args.max_age_days is not None and age_days > args.max_age_days:
        counts["aged_out"] = len(leads)
    else:
        applied = []
        for key in ("tracker_path", "packages_tracker_path"):
            if prefs.get(key):
                applied += pr.load_applied(prefs[key])
        known = feed_positions(prefs) + queued_positions()
        seen_path = STATE / "seen.json"
        seen = set(json.loads(seen_path.read_text())) if seen_path.exists() else set()
        for row in leads:
            row.update({"age": f"{int(age_days)}d", "age_days": age_days})
            if pr.is_tracked(row, known):
                counts["in_feed"] += 1
            elif not pr.matches(row, prefs):
                counts["filtered"] += 1
            elif applied and pr.is_tracked(row, applied):
                counts["tracked"] += 1
            else:
                # Location is left out of the hash: the same lead can arrive with and
                # without one, and the email never carries it for SWEList.
                h = pr.row_hash({**row, "location": source})
                if h in seen:
                    counts["seen"] += 1
                    continue
                row["hash"], row["source"] = h, source
                new_rows.append(row)
                seen.add(h)
                known.append((pr._norm_company(row["company"]), pr._norm_role(row["role"])))
                counts["new"] += 1
        if not args.dry_run:
            seen_path.write_text(json.dumps(sorted(seen)))
            with open(STATE / "queue.jsonl", "a") as f:
                for row in new_rows:
                    f.write(json.dumps(row) + "\n")

    if not args.dry_run and args.msg:
        mail_seen[args.msg] = {"list": args.list, "date": args.date, "rows": len(leads), **counts}
        mail_seen_path.write_text(json.dumps(mail_seen, indent=2))

    print(json.dumps({"list": args.list, "date": args.date, "rows": len(leads), **counts,
                      "new_rows": new_rows}, indent=2))

if __name__ == "__main__":
    main()
