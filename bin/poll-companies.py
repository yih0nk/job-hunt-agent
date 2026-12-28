#!/usr/bin/env python3
"""Poll the curated company watchlist's job boards directly and emit new internships.

The GitHub feeds only list what someone submitted. This reads each watched company's
own ATS (Greenhouse, Ashby, Lever, Workday) through its public JSON API, keeps
internship postings, and runs them through the same filters, tracker dedup, seen-hash
store and age window as bin/poll-repo.py, so a role found here and in a feed is
reported once.

Usage:
    python3 bin/poll-companies.py --config config/preferences.yaml --max-age-days 7
    python3 bin/poll-companies.py --group startups --ignore-seen      # ad-hoc look
Watchlist: config/watchlist.yaml (groups of {name, ats, board, priority?}).
`custom` and `unresolved` entries are listed in the output and skipped.
"""
import argparse, concurrent.futures as cf, datetime as dt, importlib.util, json, re, sys
import http.client, http.cookiejar, time, urllib.error, urllib.request
from pathlib import Path

BIN = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("poll_repo", BIN / "poll-repo.py")
pr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pr)
DATA, STATE = pr.DATA, pr.STATE   # data folder, resolved once in bin/datadir.py

UA = {"User-Agent": "job-hunt-agent"}
INTERN = re.compile(r"\b(intern|interns|internship|co-?op|apprentice\w*)\b", re.I)
# Direct boards list every term and audience, unlike the curated feeds. Drop what is
# plainly out before the Matcher spends a JD pull on it: other terms with no summer
# mention, high-school programs, art roles, and foreign-only sites that a US city name
# would otherwise wave through ("Costa Rica, San Jose").
OFF_TERM = re.compile(r"\b(spring|fall|autumn|winter)\b", re.I)
SUMMER = re.compile(r"\bsummer\b", re.I)
NOT_FOR_HIM = re.compile(r"high[- ]school|illustrat\w*|\bartist\b|animator|technician|"
                         r"financial analyst|public policy|vendor manager|logistics|"
                         r"security specialist|stagiaire", re.I)
FOREIGN_ONLY = re.compile(r"costa rica|malaysia|penang|basel|mexico|guadalajara|brazil|"
                          r"argentina|colombia|india|philippines|poland|romania|ireland|"
                          r"united kingdom|\buk\b|london|germany|france|netherlands|spain|"
                          r"singapore|japan|china|taiwan|korea|israel|australia", re.I)
US_OR_CA = re.compile(r"united states|\bus\b|\busa\b|canada|remote", re.I)

def plainly_out(row):
    if NOT_FOR_HIM.search(row["role"]):
        return "not_for_him"
    if OFF_TERM.search(row["role"]) and not SUMMER.search(row["role"]):
        return "off_term"
    loc = row["location"]
    if FOREIGN_ONLY.search(loc) and not US_OR_CA.search(loc) and not pr.US_STATES.keys() & set(re.findall(r"\b[A-Z]{2}\b", loc)):
        return "foreign"
    return None

WORKDAY_PAGES = 5          # x 20 postings per search; intern searches rarely exceed this
NOW = dt.datetime.now(dt.timezone.utc)
CTX = None                 # one SSL context for every request (building it per call costs ~50 ms)

BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/128 Safari/537.36")

def get_raw(url, data=None, headers=None, opener=None):
    """GET (or POST JSON when data is given) with one retry. Returns (body_text, headers)."""
    h = dict(UA)
    h.update(headers or {})
    body = None
    if data is not None:
        h["Content-Type"] = "application/json"
        body = json.dumps(data).encode()
    req = urllib.request.Request(url, data=body, headers=h)
    for attempt in range(2):   # one retry: DNS / connection blips should not lose a company
        try:
            if opener:
                r = opener.open(req, timeout=20)
            else:
                r = urllib.request.urlopen(req, timeout=20, context=CTX)
            with r:
                return r.read().decode("utf-8", "replace"), r.headers
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt:     # back off once on rate limiting, else fail fast
                raise
            time.sleep(15)
        except (urllib.error.URLError, TimeoutError, http.client.IncompleteRead, ConnectionError):
            if attempt:
                raise
            time.sleep(2)

def get_json(url, data=None, headers=None, opener=None):
    return json.loads(get_raw(url, data, headers, opener)[0])

def days_since(ts):
    """ISO-8601 string or epoch milliseconds -> days ago (None if unparseable)."""
    if ts is None:
        return None
    try:
        if isinstance(ts, (int, float)):
            t = dt.datetime.fromtimestamp(ts / 1000, dt.timezone.utc)
        else:
            t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=dt.timezone.utc)
        return max(0.0, round((NOW - t).total_seconds() / 86400, 1))
    except Exception:
        return None

def workday_age(posted_on):
    """Workday's 'Posted Today' / 'Posted Yesterday' / 'Posted 3 Days Ago' / '30+ Days Ago'."""
    s = (posted_on or "").lower()
    if "today" in s:
        return 0.0
    if "yesterday" in s:
        return 1.0
    m = re.search(r"(\d+)\+?\s*day", s)
    return float(m.group(1)) if m else None

# --- one fetcher per ATS; each returns rows {role, url, location, age_days, is_intern} ---

def fetch_greenhouse(board):
    d = get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs")
    return [{"role": j["title"], "url": j.get("absolute_url", ""),
             "location": (j.get("location") or {}).get("name", ""),
             "age_days": days_since(j.get("first_published") or j.get("updated_at")),
             "is_intern": bool(INTERN.search(j["title"]))} for j in d.get("jobs", [])]

def fetch_ashby(board):
    d = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{board}")
    rows = []
    for j in d.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        rows.append({"role": j["title"], "url": j.get("jobUrl", ""),
                     "location": " · ".join(l for l in locs if l),
                     "age_days": days_since(j.get("publishedAt")),
                     "is_intern": bool(INTERN.search(j["title"])) or j.get("employmentType") == "Intern"})
    return rows

def fetch_lever(board):
    d = get_json(f"https://api.lever.co/v0/postings/{board}?mode=json")
    rows = []
    for j in d:
        cat = j.get("categories") or {}
        rows.append({"role": j.get("text", ""), "url": j.get("hostedUrl", ""),
                     "location": cat.get("location", "") or ", ".join(cat.get("allLocations") or []),
                     "age_days": days_since(j.get("createdAt")),
                     "is_intern": bool(INTERN.search(j.get("text", "")))
                                  or "intern" in (cat.get("commitment") or "").lower()})
    return rows

def fetch_workday(board):
    tenant, wd, site = board.split("|")
    base = f"https://{tenant}.{wd}.myworkdayjobs.com"
    rows, seen_paths = [], set()
    for text in ("intern", "co-op"):
        for page in range(WORKDAY_PAGES):
            d = get_json(f"{base}/wday/cxs/{tenant}/{site}/jobs",
                         {"limit": 20, "offset": page * 20, "searchText": text, "appliedFacets": {}})
            posts = d.get("jobPostings", [])
            for j in posts:
                path = j.get("externalPath", "")
                if path in seen_paths:
                    continue
                seen_paths.add(path)
                rows.append({"role": j.get("title", ""), "url": f"{base}/en-US/{site}{path}",
                             "location": j.get("locationsText", ""),
                             "age_days": workday_age(j.get("postedOn")),
                             "is_intern": bool(INTERN.search(j.get("title", "")))})
            if len(posts) < 20:
                break
    return rows


# --- custom career sites (big tech) ------------------------------------------------
# Each reads the site's own public search API, the same JSON its careers page loads.
# Tesla and Meta block scripted requests; Uber and eBay expose no stable endpoint.
# Those stay as gaps the feeds cover.

def _intern_row(role, url, location, age_days, **extra):
    return {"role": role, "url": url, "location": location, "age_days": age_days,
            "is_intern": bool(INTERN.search(role)) or extra.get("intern_flag", False),
            "deadline": extra.get("deadline")}

def fetch_google(_):
    rows, page = [], 1
    while page <= 10:
        html, _h = get_raw("https://www.google.com/about/careers/applications/jobs/results"
                           f"?q=intern&target_level=INTERN_AND_APPRENTICE&page={page}",
                           headers={"User-Agent": BROWSER_UA})
        m = re.search(r"AF_initDataCallback\(\{key: 'ds:1'.*?data:(.*?), sideChannel", html, re.S)
        if not m:
            break
        data = json.loads(m.group(1))
        jobs = data[0] or []
        for j in jobs:
            slug = re.sub(r"[^a-z0-9]+", "-", j[1].lower()).strip("-")
            locs = "; ".join(l[0] for l in (j[9] or []) if l)
            note = json.dumps(j[15]) if len(j) > 15 else ""
            dl = re.search(r"before\W*(?:<b>)?\W*([A-Z][a-z]+ \d{1,2}, \d{4})", note)
            rows.append(_intern_row(j[1], f"https://www.google.com/about/careers/applications/jobs/results/{j[0]}-{slug}",
                                    locs, days_since((j[12] or [None])[0] * 1000 if j[12] else None),
                                    intern_flag=True, deadline=dl.group(1) if dl else None))
        total = data[2] if len(data) > 2 and isinstance(data[2], int) else 0
        if not jobs or page * 20 >= (total or 0):
            break
        page += 1
    return rows

def fetch_amazon(_):
    rows, offset = [], 0
    while offset < 1000:
        d = get_json("https://www.amazon.jobs/en/search.json?base_query=intern&result_limit=100"
                     f"&offset={offset}&sort=recent", headers={"User-Agent": BROWSER_UA})
        jobs = d.get("jobs", [])
        for j in jobs:
            try:
                age = days_since(dt.datetime.strptime(j["posted_date"], "%B %d, %Y")
                                 .replace(tzinfo=dt.timezone.utc).isoformat())
            except Exception:
                age = None
            if not re.search(r"\b(USA|CAN)$", j.get("normalized_location", "")):
                continue
            rows.append(_intern_row(j["title"], "https://www.amazon.jobs" + j.get("job_path", ""),
                                    j.get("normalized_location", ""), age))
        offset += 100
        if len(jobs) < 100 or offset >= d.get("hits", 0):
            break
    return rows

def fetch_microsoft(_):
    rows, start = [], 0
    while start < 500:
        d = get_json("https://apply.careers.microsoft.com/api/pcsx/search?domain=microsoft.com"
                     f"&query=intern&start={start}&num=100", headers={"User-Agent": BROWSER_UA})["data"]
        pos = d.get("positions", [])
        for p in pos:
            rows.append(_intern_row(p["name"], "https://apply.careers.microsoft.com" + p.get("positionUrl", ""),
                                    "; ".join(p.get("locations") or []),
                                    days_since((p.get("postedTs") or p.get("creationTs") or 0) * 1000 or None)))
        start += len(pos)
        if not pos or start >= d.get("count", 0):
            break
    return rows

def fetch_apple(_):
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar),
                                     urllib.request.HTTPSHandler(context=CTX))
    _b, h = get_raw("https://jobs.apple.com/api/v1/CSRFToken", headers={"User-Agent": BROWSER_UA}, opener=op)
    tok = h.get("x-apple-csrf-token", "")
    rows, page = [], 1
    while page <= 10:
        body = {"query": "", "filters": {"teams": [{"team": "teamsAndSubTeams-STDNT",
                                                    "subTeam": "subTeam-INTRN"}]},
                "page": page, "locale": "en-us", "sort": "newest",
                "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}}
        d = get_json("https://jobs.apple.com/api/v1/search", body,
                     {"User-Agent": BROWSER_UA, "x-apple-csrf-token": tok}, op)["res"]
        res = d.get("searchResults") or []
        for p in res:
            locs = "; ".join(", ".join(x for x in (l.get("name"), l.get("countryName")) if x)
                             for l in p.get("locations") or [])
            rows.append(_intern_row(p["postingTitle"],
                                    f"https://jobs.apple.com/en-us/details/{p['positionId']}/{p.get('transformedPostingTitle','')}",
                                    locs, days_since(p.get("postDateInGMT")), intern_flag=True))
        if not res or page * 20 >= d.get("totalRecords", 0):
            break
        page += 1
    return rows

def fetch_netflix(_):
    d = get_json("https://explore.jobs.netflix.net/api/apply/v2/jobs?domain=netflix.com&query=intern&num=100",
                 headers={"User-Agent": BROWSER_UA})
    return [_intern_row(p["name"], p.get("canonicalPositionUrl", ""), p.get("location", ""),
                        days_since((p.get("t_create") or 0) * 1000 or None))
            for p in d.get("positions", [])]

def fetch_tiktok(_):
    rows, offset = [], 0
    while offset < 4000:
        d = get_json("https://api.lifeattiktok.com/api/v1/public/supplier/search/job/posts",
                     {"keyword": "intern", "limit": 100, "offset": offset, "job_category_id_list": [],
                      "location_code_list": [], "subject_id_list": [],
                      "recruitment_id_list": []},
                     {"website-path": "tiktok", "User-Agent": BROWSER_UA})["data"]
        posts = d.get("job_post_list") or []
        for p in posts:
            c, parts = p.get("city_info"), []
            while c:
                parts.append(c.get("en_name") or "")
                c = c.get("parent")
            if parts and parts[-1] not in ("United States of America", "Canada"):
                continue       # the API's location filter takes city codes only
            intern = ((p.get("recruit_type") or {}).get("en_name") or "").lower() == "intern"
            rows.append(_intern_row(p["title"], f"https://lifeattiktok.com/search/{p['id']}",
                                    ", ".join(x for x in parts if x), None, intern_flag=intern))
        offset += 100
        if len(posts) < 100 or offset >= d.get("count", 0):
            break
    return rows

def fetch_oracle(_):
    rows, offset = [], 0
    base = "https://eeho.fa.us2.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    while offset < 600:
        d = get_json(f"{base}?onlyData=true&expand=requisitionList&finder=findReqs;siteNumber=CX_45001,"
                     f"keyword=intern,limit=100,offset={offset},sortBy=POSTING_DATES_DESC")
        item = (d.get("items") or [{}])[0]
        reqs = item.get("requisitionList") or []
        for r in reqs:
            rows.append(_intern_row(r["Title"],
                                    f"https://careers.oracle.com/jobs/#en/sites/jobsearch/job/{r['Id']}",
                                    r.get("PrimaryLocation", ""), days_since(r.get("PostedDate"))))
        offset += 100
        if len(reqs) < 100 or offset >= item.get("TotalJobsCount", 0):
            break
    return rows

def fetch_ibm(_):
    rows = []
    for start in range(0, 500, 100):          # the API rejects size > 100
        d = get_json("https://www-api.ibm.com/search/api/v2",
                     {"appId": "careers", "scopes": ["careers2"], "size": 100, "from": start,
                      "query": {"bool": {"must": [{"simple_query_string": {"query": "intern",
                                                                            "fields": ["title^3"]}}]}},
                      "_source": ["title", "url", "field_keyword_19", "dcdate"]})
        hits = d["hits"]["hits"]
        # Locations read "Austin, US" / "Markham, CA" / "Hursley, GB": keep US, Canada, multi-site.
        hits_ok = [h for h in hits if re.search(r"(,\s*(US|CA)|Multiple Cities)\s*$",
                                                h["_source"].get("field_keyword_19", "") or "Multiple Cities")]
        rows += [_intern_row(h["_source"]["title"], h["_source"].get("url", ""),
                             h["_source"].get("field_keyword_19", ""), days_since(h["_source"].get("dcdate")))
                 for h in hits_ok]
        if len(hits) < 100:
            break
    return rows

def fetch_bloomberg(_):
    html, _h = get_raw("https://bloomberg.avature.net/careers/SearchJobs/intern?jobRecordsPerPage=100",
                       headers={"User-Agent": BROWSER_UA})
    rows = []
    for m in re.finditer(r'<a class="link" href="(https://bloomberg\.avature\.net/careers/JobDetail/[^"]+)">\s*(.*?)\s*</a>'
                         r'.*?list-item-location">(.*?)</span>', html, re.S):
        rows.append(_intern_row(m.group(2).strip(), m.group(1), m.group(3).strip(), None))
    return rows

CUSTOM = {"google": fetch_google, "amazon": fetch_amazon, "microsoft": fetch_microsoft,
          "apple": fetch_apple, "netflix": fetch_netflix, "tiktok": fetch_tiktok,
          "oracle": fetch_oracle, "ibm": fetch_ibm, "bloomberg": fetch_bloomberg}

def fetch_custom(board):
    return CUSTOM[board](board)

FETCHERS = {"greenhouse": fetch_greenhouse, "ashby": fetch_ashby,
            "lever": fetch_lever, "workday": fetch_workday, "custom": fetch_custom}

def load_watchlist(path, groups=None):
    data = pr.load_yaml(path) or {}
    out = []
    for group, entries in data.items():
        if groups and group not in groups:
            continue
        for e in entries or []:
            out.append({**e, "group": group})
    return out

def queued_keys():
    """company+role keys already in the queue from any source (feeds, email, earlier runs)."""
    keys = set()
    q = STATE / "queue.jsonl"
    if q.exists():
        for line in q.open():
            try:
                r = json.loads(line)
            except Exception:
                continue
            keys.add((pr._norm_company(r.get("company", "")), frozenset(pr._norm_role(r.get("role", "")))))
    return keys

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/preferences.yaml")
    ap.add_argument("--watchlist", default="config/watchlist.yaml")
    ap.add_argument("--max-age-days", type=float, default=None,
                    help="Only postings first published within this many days.")
    ap.add_argument("--group", action="append", help="Only these watchlist groups (repeatable).")
    ap.add_argument("--ignore-seen", action="store_true",
                    help="Query mode: no dedup against seen.json and nothing recorded.")
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()
    global CTX
    CTX = pr.ssl_ctx()
    pr.datadir.require(DATA, pr.MODE)
    prefs = pr.load_yaml(DATA / args.config)
    watch = load_watchlist(DATA / args.watchlist, args.group)

    STATE.mkdir(exist_ok=True)
    seen_path = STATE / "seen.json"
    seen = set(json.loads(seen_path.read_text())) if seen_path.exists() else set()
    applied = []
    for key in ("tracker_path", "packages_tracker_path"):
        if prefs.get(key):
            applied += pr.load_applied(prefs[key])
    in_queue = queued_keys()

    def has_poller(e):
        return e.get("ats") in FETCHERS and e.get("board") and \
            (e["ats"] != "custom" or e["board"] in CUSTOM)
    pollable = [e for e in watch if has_poller(e)]
    skipped = {"custom_no_poller": sorted(e["name"] for e in watch
                                          if e.get("ats") == "custom" and not has_poller(e)),
               "unresolved": sorted(e["name"] for e in watch if e.get("ats") not in FETCHERS)}

    # Boards that publish no posting date (TikTok, Bloomberg) get a first-seen date instead.
    # The first run records everything already up as a baseline and reports none of it;
    # after that, a URL the board shows for the first time counts as posted that day.
    fs_path = STATE / "first-seen.json"
    first_seen = json.loads(fs_path.read_text()) if fs_path.exists() else {}
    known_boards = set(first_seen)
    today = NOW.date().isoformat()
    def undated_age(board_key, url):
        urls = first_seen.setdefault(board_key, {})
        if url not in urls:
            urls[url] = today if board_key in known_boards else "baseline"
        if urls[url] == "baseline":
            return None
        return float((NOW.date() - dt.date.fromisoformat(urls[url])).days)

    def run(e):
        try:
            return e, FETCHERS[e["ats"]](e["board"]), None
        except Exception as ex:
            return e, [], f"{type(ex).__name__}: {ex}"

    stats = {"companies_polled": 0, "postings_seen": 0, "intern_postings": 0,
             "pre_filtered": 0, "passed_filters": 0, "already_tracked": 0, "in_feed": 0, "aged_out": 0}
    errors, per_company, new_rows = {}, {}, []
    with cf.ThreadPoolExecutor(args.workers) as ex:
        for e, rows, err in ex.map(run, pollable):
            if err:
                errors[e["name"]] = err
                continue
            stats["companies_polled"] += 1
            stats["postings_seen"] += len(rows)
            n_new = n_intern = 0
            bkey = f"{e['ats']}:{e['board']}"
            for r in rows:
                if r["age_days"] is None and r.get("url"):
                    r["age_days"] = undated_age(bkey, r["url"])
                if not r["is_intern"]:
                    continue
                n_intern += 1
                row = {"company": e["name"], "role": r["role"], "url": r["url"],
                       "location": r["location"], "age_days": r["age_days"],
                       "age": "" if r["age_days"] is None else f"{int(r['age_days'])}d"}
                if r.get("deadline"):
                    row["deadline"] = r["deadline"]
                why = plainly_out(row)
                if why:
                    stats["pre_filtered"] += 1
                    continue
                if not pr.matches(row, prefs):
                    continue
                if applied and pr.is_tracked(row, applied):
                    stats["already_tracked"] += 1
                    continue
                if args.max_age_days is not None and (row["age_days"] is None
                                                      or row["age_days"] > args.max_age_days):
                    stats["aged_out"] += 1
                    continue
                stats["passed_filters"] += 1
                h = pr.row_hash(row)
                key = (pr._norm_company(row["company"]), frozenset(pr._norm_role(row["role"])))
                if not args.ignore_seen and (h in seen or key in in_queue):
                    if key in in_queue and h not in seen:
                        stats["in_feed"] += 1
                    continue
                row.update({"hash": h, "source": f"watchlist:{e['group']}",
                            "priority": e.get("priority", "normal")})
                new_rows.append(row)
                seen.add(h)
                in_queue.add(key)
                n_new += 1
            stats["intern_postings"] += n_intern
            if n_intern:
                per_company[e["name"]] = {"intern_postings": n_intern, "new": n_new}

    if not args.ignore_seen:
        fs_path.write_text(json.dumps(first_seen))
        seen_path.write_text(json.dumps(sorted(seen)))
        with open(STATE / "queue.jsonl", "a") as f:
            for row in new_rows:
                f.write(json.dumps(row) + "\n")

    new_rows.sort(key=lambda r: (r["priority"] == "low", r["age_days"] if r["age_days"] is not None else 99))
    print(json.dumps({**stats, "new": len(new_rows), "max_age_days": args.max_age_days,
                      "skipped": skipped, "errors": errors, "per_company": per_company,
                      "new_rows": new_rows}, indent=2))

if __name__ == "__main__":
    main()
