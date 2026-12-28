#!/usr/bin/env python3
"""Poll a GitHub listing repo, parse its markdown job table, apply hard filters,
and emit only roles not seen before.

Diff strategy: each row is hashed on (company, role_text, location) so table
re-sorts and changed tracking-links do not produce false "new" rows. Seen hashes
persist in state/seen.json; brand-new roles are appended to state/queue.jsonl.

Usage:
    python3 bin/poll-repo.py --config config/preferences.yaml
Stdlib HTTP only; needs PyYAML for config parsing.
config/ and state/ live in the data folder (see bin/datadir.py).
"""
import argparse, datetime as dt, hashlib, json, os, re, ssl, sys, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import datadir

DATA, MODE = datadir.resolve()
STATE = DATA / "state"

def ssl_ctx():
    """Portable CA context: prefer certifi (fixes python.org builds with no CA bundle)."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()

def load_yaml(p):
    import yaml
    with open(os.path.expanduser(p)) as f:
        return yaml.safe_load(f)

def fetch(repo, branch, file):
    url = f"https://raw.githubusercontent.com/{repo}/{branch}/{file}"
    req = urllib.request.Request(url, headers={"User-Agent": "job-hunt-agent"})
    with urllib.request.urlopen(req, timeout=30, context=ssl_ctx()) as r:
        return r.read().decode("utf-8", "replace")

# Markdown link -> (text, url); plain text passes through.
LINK = re.compile(r"\[(.*?)\]\((.*?)\)")

def cell_parts(cell):
    m = LINK.search(cell)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return cell.strip(), ""

ISO_DATE = re.compile(r"^\s*(\d{4})-(\d{2})-(\d{2})")
# Split a markdown table row on unescaped pipes; "\|" inside a cell is a literal pipe
# (Jobbie writes "US \| WA \| Bellevue" locations).
CELL_SPLIT = re.compile(r"(?<!\\)\|")

def split_cells(line):
    return [c.replace("\\|", "|").strip() for c in CELL_SPLIT.split(line.strip().strip("|"))]

def header_cols(cells):
    """Map column roles to indexes from a header row. Handles the DereC4 layout
    (Company | Role | Location | Application | Age) and the Jobbie layout
    (Company | Role | Location | Posted | Link | Apply with Jobbie)."""
    low = [c.lower() for c in cells]
    def find(*keys):
        for i, c in enumerate(low):
            if any(k in c for k in keys):
                return i
        return None
    return {"company": find("company") if find("company") is not None else 0,
            "role": find("role", "title", "position") if find("role", "title", "position") is not None else 1,
            "location": find("location") if find("location") is not None else 2,
            "age": find("age", "posted", "date"),
            "link": find("link", "application", "apply")}

DEFAULT_COLS = {"company": 0, "role": 1, "location": 2, "age": 3, "link": None}

def parse_table(md):
    """Yield dict rows from every pipe table in the markdown. Header-aware: the age
    may be a relative '3d' or an ISO 'Posted' date, and the apply link may sit in the
    Role cell (DereC4) or in its own Link column (Jobbie)."""
    rows, cols = [], DEFAULT_COLS
    for line in md.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = split_cells(line)
        if not cells or all(set(c) <= set("-: ") for c in cells):
            continue  # separator row
        low = [c.lower() for c in cells]
        if "company" in low and "role" in " ".join(low):
            cols = header_cols(cells)
            continue  # header row
        if len(cells) < 3:
            continue
        def cell(i):
            return cells[i] if i is not None and i < len(cells) else ""
        company, _ = cell_parts(cell(cols["company"]))
        role_text, role_url = cell_parts(cell(cols["role"]))
        location, _ = cell_parts(cell(cols["location"]))
        age_raw, _ = cell_parts(cell(cols["age"]))
        if not role_url and cols["link"] is not None:
            _, role_url = cell_parts(cell(cols["link"]))
        if not (company and role_text):
            continue
        rows.append({"company": company, "role": role_text, "url": role_url,
                     "location": location, "age": age_raw,
                     "age_days": age_to_days(age_raw)})
    return rows

def age_to_days(s):
    """Parse the listing 'Age' cell ('0d','3d','2w','1mo','1h','1y') to days. None if unknown."""
    if not s:
        return None
    iso = ISO_DATE.match(s)
    if iso:  # an ISO "Posted" date (Jobbie): exact age in days, never negative
        try:
            posted = dt.date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
            return float(max(0, (dt.date.today() - posted).days))
        except ValueError:
            return None
    m = re.match(r"\s*(\d+)\s*(h|hr|hrs|hour|hours|d|day|days|w|wk|week|weeks|mo|mon|month|months|y|yr|year|years)?",
                 s.strip().lower())
    if not m:
        return None
    n = int(m.group(1))
    unit = (m.group(2) or "d")[0:2]
    if unit.startswith("h"):
        return n / 24.0
    if unit.startswith("w"):
        return n * 7
    if unit == "mo" or unit.startswith("mo"):
        return n * 30
    if unit.startswith("y"):
        return n * 365
    return float(n)  # days

def _strip_tags(s):
    import html as _html
    return _html.unescape(re.sub(r"<[^>]+>", "", s)).strip()

def parse_html_table(html_text):
    """Parse an HTML <table> listing (e.g. SimplifyJobs). Columns:
    Company | Role | Location | Application | Age. The Application cell's first
    non-simplify.jobs href is the real ATS URL, so no redirect resolution is needed.
    '↳' in the company cell means 'same company as the row above'."""
    rows, prev_company = [], ""
    for tr in re.findall(r"<tr>(.*?)</tr>", html_text, re.DOTALL):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.DOTALL)
        if len(tds) < 4:
            continue
        company = _strip_tags(tds[0])
        if company in ("", "↳") or "8618" in company:
            company = prev_company
        else:
            prev_company = company
        role = _strip_tags(tds[1])
        location = _strip_tags(tds[2])
        hrefs = re.findall(r'href="([^"]+)"', tds[3])
        url = next((h for h in hrefs if "simplify.jobs" not in h), hrefs[0] if hrefs else "")
        age_raw = _strip_tags(tds[4]) if len(tds) > 4 else ""
        if not (company and role):
            continue
        rows.append({"company": company, "role": role, "url": url,
                     "location": location, "age": age_raw,
                     "age_days": age_to_days(age_raw)})
    return rows

def role_type_match(role, role_types):
    """Short tokens (<=3 chars: ai/ml/swe) need a full-word match so they don't hit
    'maintenance'/'html'. Longer tokens prefix-match so 'software engineer' also catches
    'software engineering'."""
    role_l = role.lower()
    for rt in role_types:
        rt = rt.lower().strip()
        boundary = r"\b" if len(rt) <= 3 else ""
        if re.search(r"\b" + re.escape(rt) + boundary, role_l):
            return True
    return False

def loc_match(loc, accept):
    """Long tokens ("San Francisco", "remote") match case-insensitively anywhere.

    Short tokens ("SF", "LA", "NYC") are matched CASE-SENSITIVELY and must not be
    followed by a lowercase letter. The feeds emit run-together multi-city cells
    ("SFNYC", "SFLA", "LATorrance, CA") where the abbreviation keeps its capitals,
    so this accepts those while rejecting "Lakewood", "Laramie", "Salt Lake City"
    and the rest of the La-city family that a plain substring match would admit.
    """
    loc_l = loc.lower()
    for a in accept:
        a = a.strip()
        if len(a) > 3:
            if a.lower() in loc_l:
                return True
        elif re.search(r"\b" + re.escape(a.upper()) + r"(?![a-z])", loc):
            return True
    return False

# --- Soft filtering (2026-09-22) ----------------------------------------------
# The scanner only drops what is OBVIOUSLY out. Anything unsure passes through to the
# Matcher, which reads the JD and makes the call. A missed role is worse than an extra
# row to score: on 2026-09-22 three Cisco San Jose roles ("San Jose California US", no
# comma) were silently dropped by a location rule that was stricter than it looked.

# Titles that are plainly not engineering. Only consulted when the title matched NONE
# of the role_types, so "Software Engineer, Finance" is never dropped for "finance".
OBVIOUS_NON_ENG = re.compile(
    r"\b(sales|marketing|account (executive|manager)|recruit\w*|talent acquisition|"
    r"human resources|\bhr\b|people operations|accounting|accountant|audit\w*|\btax\b|"
    r"legal|paralegal|attorney|communications|public relations|videograph\w*|"
    r"content (creator|writer)|copywrit\w*|editorial|journalis\w*|customer success|"
    r"customer service|help ?desk|it support|desktop support|business analyst|"
    r"business development|strategy|merchandis\w*|supply chain|procurement|"
    r"mechanical|civil|chemical|manufacturing engineer|process engineer|quality engineer|"
    r"industrial engineer|graphic design\w*|ux design\w*|ui/ux|product design\w*|"
    r"product manag\w*|program manag\w*|project manag\w*|finance intern|"
    r"investment banking|private equity|real estate|nurs\w*|pharmac\w*|clinical research)\b",
    re.I)

US_STATES = {  # abbreviation -> name
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california",
    "CO": "colorado", "CT": "connecticut", "DE": "delaware", "FL": "florida", "GA": "georgia",
    "HI": "hawaii", "ID": "idaho", "IL": "illinois", "IN": "indiana", "IA": "iowa",
    "KS": "kansas", "KY": "kentucky", "LA": "louisiana", "ME": "maine", "MD": "maryland",
    "MA": "massachusetts", "MI": "michigan", "MN": "minnesota", "MS": "mississippi",
    "MO": "missouri", "MT": "montana", "NE": "nebraska", "NV": "nevada",
    "NH": "new hampshire", "NJ": "new jersey", "NM": "new mexico", "NY": "new york",
    "NC": "north carolina", "ND": "north dakota", "OH": "ohio", "OK": "oklahoma",
    "OR": "oregon", "PA": "pennsylvania", "RI": "rhode island", "SC": "south carolina",
    "SD": "south dakota", "TN": "tennessee", "TX": "texas", "UT": "utah", "VT": "vermont",
    "VA": "virginia", "WA": "washington", "WV": "west virginia", "WI": "wisconsin",
    "WY": "wyoming", "DC": "district of columbia"}
# Soft rule default for `locations.ok_states`: states never treated as "obviously out".
OK_STATES = {"CA", "WA", "NY", "NJ"}
FOREIGN = ["united kingdom", "uk", "london", "england", "ireland", "dublin", "germany",
           "berlin", "munich", "france", "paris", "netherlands", "amsterdam", "rotterdam",
           "switzerland", "zurich", "india", "bangalore", "bengaluru", "hyderabad", "china",
           "shanghai", "beijing", "shenzhen", "hong kong", "singapore", "japan", "tokyo",
           "korea", "seoul", "taiwan", "israel", "tel aviv", "australia", "sydney",
           "brazil", "mexico", "poland", "spain", "italy", "sweden", "denmark", "finland",
           "norway", "czech", "czechia", "prague", "costa rica", "malaysia", "penang", "romania", "portugal", "philippines", "vietnam", "uae", "dubai",
           "belgium", "austria", "hungary", "turkey", "greece", "ukraine", "serbia", "bulgaria",
           "croatia", "slovakia", "estonia", "lithuania", "latvia", "luxembourg", "scotland",
           "argentina", "chile", "colombia", "peru", "new zealand", "indonesia", "thailand",
           "qatar", "saudi arabia", "pakistan", "egypt", "south africa", "nigeria", "kenya"]
AMBIGUOUS = re.compile(r"locations|multiple|various|several|anywhere|remote|hybrid|"
                       r"united states|\busa?\b|north america|nationwide|tbd|flexible", re.I)

def loc_obviously_out(loc, accept_canada=True, accept_all_us=False, ok_states=OK_STATES):
    """True only when the location names places and ALL of them are outside the
    accepted area. Empty, truncated, multi-site, or unparseable cells return False.
    accept_all_us: every US state counts as accepted (only foreign places drop)."""
    if not loc or not loc.strip() or AMBIGUOUS.search(loc):
        return False
    loc_l = loc.lower()
    if accept_canada and re.search(r"canada|\b(on|bc|qc|ab)\b|ontario|british columbia|quebec|alberta", loc_l):
        return False
    found_out, found_ok = False, False
    for ab, name in US_STATES.items():
        if re.search(r"(?<![A-Za-z])" + ab + r"(?![A-Za-z])", loc) or name in loc_l:
            if accept_all_us or ab in ok_states:
                found_ok = True
            else:
                found_out = True
    for c in FOREIGN:
        if re.search(r"\b" + re.escape(c) + r"\b", loc_l):
            found_out = True
    return found_out and not found_ok

# --- Location allowlist (2026-10-14) -------------------------------------------
# Yihan: only all of CA and WA, plus the NYC, Boston, Chicago, Austin and Dallas metros.
# US-remote and Canada still pass. A multi-city cell passes if ANY city is allowed.
# Enabled by `locations.allowlist` in preferences.yaml (replaces accept_all_us).
# Each metro city carries its state so "Cambridge, UK", "Arlington, VA", "Burlington, VT"
# and "Lexington, KY" don't sneak in. A metro city named with no state at all is trusted.
METROS = {
    # state, cities, regexes that mean the city itself, {other state: cities}
    "nyc": ("NY", ["new york city", "nyc", "manhattan", "brooklyn", "queens", "bronx",
                   "staten island", "long island city"],
            # Alone, "New York" is ambiguous with the state (upstate rows say
            # "USA - New York - Malta"); only these spellings mean the city.
            [r"^\s*new york\s*$", r"new york,?\s+(ny|new york)\b", r"\bny,?\s+new york\b",
             r"new york\s*-\s*ny\b"],
            {"NJ": ["jersey city", "hoboken", "newark", "weehawken"]}),
    "boston": ("MA", ["boston", "cambridge", "somerville", "waltham", "burlington", "lexington",
                      "bedford", "woburn", "needham", "newton", "quincy", "watertown", "brookline",
                      "medford", "wakefield", "framingham", "marlborough", "westborough",
                      "north reading", "andover", "chelmsford", "lowell", "natick", "wellesley",
                      "dedham", "canton", "braintree", "billerica", "maynard", "acton",
                      "boxborough", "littleton", "wilmington", "devens", "hopkinton"], [], {}),
    "chicago": ("IL", ["chicago", "evanston", "schaumburg", "naperville", "oak brook", "deerfield",
                       "northbrook", "skokie", "rosemont", "lincolnshire", "itasca",
                       "downers grove", "lombard", "lake forest", "elk grove village",
                       "hoffman estates", "arlington heights", "des plaines", "glenview",
                       "mettawa", "oakbrook terrace", "rolling meadows", "lisle",
                       "warrenville", "riverwoods", "northfield", "bannockburn"], [], {}),
    "austin": ("TX", ["austin", "round rock", "cedar park", "pflugerville", "georgetown",
                      "leander", "kyle", "san marcos"], [], {}),
    "dallas": ("TX", ["dallas", "irving", "las colinas", "plano", "richardson", "frisco",
                      "addison", "fort worth", "arlington", "grapevine", "coppell", "carrollton",
                      "allen", "mckinney", "lewisville", "westlake", "farmers branch",
                      "garland", "denton", "southlake", "roanoke"], [], {}),
}
# Default for `locations.allowlist.aliases`: short names that are always accepted.
ALLOWED_ALIASES = ["SF", "LA", "NYC", "DFW", "Bay Area", "Silicon Valley", "SoCal"]
CANADA = re.compile(r"canada|\b(on|bc|qc|ab)\b|ontario|british columbia|quebec|alberta|"
                    r"toronto|vancouver|waterloo|montreal|ottawa|calgary", re.I)
REMOTE = re.compile(r"\bremote\b", re.I)
# "Washington, DC" is not Washington state.
DC = re.compile(r"washington,?\s*(d\.?\s?c\b\.?|district of columbia)|district of columbia", re.I)

def states_named(loc):
    """US state abbreviations named in a location cell."""
    loc_l = loc.lower()
    return {ab for ab, name in US_STATES.items()
            if re.search(r"(?<![A-Za-z])" + ab + r"(?![A-Za-z])", loc)
            or re.search(r"\b" + name + r"\b", loc_l)}

def metro_hit(loc, states, metros=None):
    loc_l = loc.lower()
    for key, (st, cities, patterns, extra) in METROS.items():
        if metros is not None and key not in metros:
            continue
        if any(re.search(p, loc_l) for p in patterns):
            return True
        for gst, gcities in [(st, cities)] + list(extra.items()):
            for c in gcities:
                if re.search(r"\b" + re.escape(c) + r"\b", loc_l) and (not states or gst in states):
                    return True
    return False

# Frequent out-of-area US cities that feeds print with no state ("Muskegon", "Dayton").
# Only consulted when the cell names no state; an unknown bare city still passes.
OUT_CITIES = ["detroit", "atlanta", "denver", "phoenix", "houston", "san antonio", "pittsburgh",
              "philadelphia", "minneapolis", "st. louis", "saint louis", "kansas city",
              "columbus", "cincinnati", "cleveland", "indianapolis", "nashville", "charlotte",
              "raleigh", "miami", "tampa", "orlando", "salt lake city", "baltimore",
              "milwaukee", "madison", "omaha", "boise", "las vegas", "albuquerque", "tucson",
              "huntsville", "muskegon", "schenectady", "dayton", "grand rapids", "ann arbor",
              "rochester", "buffalo", "albany", "hartford", "reston", "herndon", "mclean",
              "chantilly", "dearborn", "wichita", "tulsa", "oklahoma city", "louisville",
              "memphis", "new orleans", "jacksonville", "fort lauderdale", "boca raton",
              "evendale", "greenville", "knoxville", "lansing", "toledo", "akron", "des moines",
              "portland", "providence", "durham", "auburn hills", "malta"]

def foreign_named(loc):
    return any(re.search(r"\b" + re.escape(c) + r"\b", loc.lower()) for c in FOREIGN)

def loc_allowed(loc, allow):
    """Allowlist decision for one location cell. True = keep.
    Cells that name no recognizable place (empty, "Multiple Locations", "United States",
    a bare unknown city) pass: the Matcher reads the JD and gates them. Cells that name
    places, none of them allowed, drop."""
    if not loc or not loc.strip():
        return True
    if allow.get("canada", True) and CANADA.search(loc):
        return True
    if allow.get("us_remote", True) and REMOTE.search(loc) and \
            (not foreign_named(loc) or re.search(r"united states|\bus\b|\busa\b", loc, re.I)):
        return True
    if loc_match(loc, allow.get("aliases", ALLOWED_ALIASES)):
        return True
    dc = bool(DC.search(loc))
    loc = DC.sub(" ", loc)
    states = states_named(loc)
    if states & set(allow.get("states", [])):
        return True
    if metro_hit(loc, states, allow.get("metros")):
        return True
    if not states and any(re.search(r"\b" + re.escape(c) + r"\b", loc.lower()) for c in OUT_CITIES):
        return False
    return not (states or dc or foreign_named(loc))

def company_listed(company_l, names):
    """Word-boundary containment, so "Booz Allen Hamilton" hits "Booz Allen"."""
    for n in names:
        n = n.lower().strip()
        if n and re.search(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])", company_l):
            return True
    return False

def matches(row, prefs):
    company_l = row["company"].lower()
    role_l = row["role"].lower()
    for bad in prefs.get("drop_if_role_contains", []):
        if bad.lower() in role_l or bad in row["role"]:
            return False
    # Hard no: defense / clearance keywords anywhere in the role title.
    for kw in prefs.get("exclude_role_keywords", []):
        if kw.lower() in role_l:
            return False
    # Hard no: excluded companies (incl. defense) and companies already applied to.
    excluded = list(prefs.get("exclude_companies", [])) + list(prefs.get("defense_companies", [])) \
        + list(prefs.get("already_applied", []))
    if company_listed(company_l, excluded):
        return False
    # Role type is SOFT: a title that matches no role_type still passes unless it is
    # plainly non-engineering. ECR's accepted `track` counts as a match.
    if not row.get("_track_ok") and not role_type_match(row["role"], prefs.get("role_types", [])):
        if OBVIOUS_NON_ENG.search(row["role"]):
            return False
    # Location allowlist (2026-10-14) when configured; otherwise the older soft rule:
    # drop only when every named place is clearly outside the accepted area.
    allow = prefs["locations"].get("allowlist")
    if allow:
        return loc_allowed(row["location"], allow)
    accept = prefs["locations"].get("accept", [])
    if loc_match(row["location"], accept):
        return True
    if loc_obviously_out(row["location"], prefs["locations"].get("accept_canada", True),
                         prefs["locations"].get("accept_all_us", False),
                         set(prefs["locations"].get("ok_states", OK_STATES))):
        return False
    return True

# --- Pending GitHub submissions (open "New Internship" issues) -----------------
# SimplifyJobs merges community submissions into its README hours to days after they
# are filed. The open issues are a leading indicator: on 2026-09-24 Meta's Production
# Engineering intern sat as issue #9698 before any feed listed it. One unauthenticated
# API call per run (GitHub allows 60/hr).
ISSUE_FIELD = re.compile(r"^###\s+(.+?)\s*$", re.M)

def parse_issue_body(body):
    parts = ISSUE_FIELD.split(body or "")
    return {parts[i].strip().lower(): parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}

def parse_issues(repo, src):
    url = f"https://api.github.com/repos/{repo}/issues?state=open&per_page=100"
    items = json.loads(fetch_url(url))
    prefix = src.get("title_prefix", "New Internship").lower()
    term = src.get("term", "Summer 2027").lower()
    max_age = src.get("max_age_days", 30)
    today, rows = dt.date.today(), []
    for it in items:
        if it.get("pull_request") or not it.get("title", "").lower().startswith(prefix):
            continue
        f = parse_issue_body(it.get("body"))
        link = f.get("link to internship posting", "").split()[0] if f.get("link to internship posting") else ""
        if not link or term not in f.get("what term(s) is this internship offered for?", "").lower():
            continue
        if "[x]" in f.get("advanced degree requirements", "").lower():
            continue
        if f.get("is this internship currently accepting applications?", "yes").lower().startswith("no"):
            continue
        age = float((today - dt.date.fromisoformat(it["created_at"][:10])).days)
        if age > max_age:
            continue
        rows.append({
            "company": f.get("company name", ""),
            "role": f.get("internship title", ""),
            "location": f.get("location", "").replace("|", "·"),
            "url": re.sub(r"[?&]fbclid=[^&]+", "", link),
            "age": f"{int(age)}d", "age_days": age,
            "sponsorship": f.get("does this internship offer sponsorship?"),
            "issue": it.get("html_url"),
        })
    return rows

# --- Early Career Radar (earlycareerradar.com) -------------------------------
# Jobs are embedded in the Next.js flight payload of the public listings page.
# robots.txt allows "/" and disallows "/api/", so we parse the public page and
# never call the API. Each object carries company/title/location/applyUrl plus
# postedAt, a pre-classified `track`, and a `hub` region.
ECR_JOB = re.compile(r'\{"id":"job_[0-9a-f]+".*?"dismissed":(?:true|false)\}')

def fetch_url(url):
    req = urllib.request.Request(url, headers={"User-Agent": "job-hunt-agent"})
    with urllib.request.urlopen(req, timeout=60, context=ssl_ctx()) as r:
        return r.read().decode("utf-8", "replace")

def parse_ecr(html_text, src):
    """Return rows in the standard scanner schema."""
    unescaped = html_text.replace('\\"', '"').replace("\\\\", "\\")
    accept_tracks = [t.lower() for t in src.get("accept_tracks", [])]
    accept_hubs = [h.lower() for h in src.get("accept_hubs", [])]
    today, rows, seen_ids = dt.date.today(), [], set()
    for m in ECR_JOB.finditer(unescaped):
        try:
            j = json.loads(m.group(0))
        except Exception:
            continue
        if j.get("id") in seen_ids or j.get("closed"):
            continue
        seen_ids.add(j["id"])
        # Region gate FIRST. ECR locations always contain commas, which would
        # trip the generic accept_metros rule and admit every international row.
        hub = (j.get("hub") or "").lower()
        if accept_hubs and hub not in accept_hubs:
            continue
        countries = [c.lower() for c in (j.get("placeCountries") or [])]
        if countries and not any(c in ("united states", "canada") for c in countries):
            continue
        age_days = None
        if j.get("postedAt"):
            try:
                age_days = float((today - dt.date.fromisoformat(j["postedAt"][:10])).days)
            except Exception:
                pass
        rows.append({
            "company": j.get("company", ""),
            "role": j.get("title", ""),
            # Append ECR's own region so accept-list entries like "Bay Area" match a
            # city string ("Santa Clara, California") that never spells the metro out.
            "location": (j.get("location", "") + (f" · {j['hub']}" if j.get("hub")
                         and j["hub"] != "Other U.S." else "")),
            "url": j.get("applyUrl", ""),
            "age": f"{int(age_days)}d" if age_days is not None else "",
            "age_days": age_days,
            "deadline": j.get("deadlineAt"),
            "track": j.get("track"),
            # A track the profile accepts bypasses the title regex: ECR's own
            # classification is more reliable than matching words in a title.
            "_track_ok": (j.get("track") or "").lower() in accept_tracks,
            "_strict_loc": True,
        })
    return rows

def row_hash(row):
    key = f"{row['company']}|{row['role']}|{row['location']}".lower()
    return hashlib.sha1(key.encode()).hexdigest()[:16]

# --- Tracker dedup: skip positions already in the applications tracker -------------
ROLE_STOP = {"intern", "internship", "summer", "winter", "fall", "spring", "co", "op",
             "coop", "2025", "2026", "2027", "2028", "the", "a", "an", "and", "of", "for",
             "software", "engineer", "engineering", "swe", "start", "undergraduate",
             "bs", "ms", "ba", "phd", "bachelor", "bachelors", "masters"}

def _norm_company(c):
    c = re.sub(r"\(.*?\)", "", c)                 # drop parentheticals
    return re.sub(r"[^a-z0-9]", "", c.lower())

def _norm_role(r):
    # Keep parenthetical team tags (e.g. "(AML-Ark)") — they distinguish roles at one company.
    toks = re.split(r"[^a-z0-9]+", r.lower())
    return {t for t in toks if t and not t.isdigit() and t not in ROLE_STOP}

def load_applied(tracker_path):
    """Parse a markdown tracker into a list of (company_norm, role_tokens).

    Column positions come from each table's header row, so both layouts work:
    the authoritative wiki/career tracker (| # | Company | Role | ...) and the
    packages tracker (| Company | Role | ...). role_tokens is None when the
    tracker doesn't know the role (e.g. a generic confirmation email), which
    is_tracked treats as matching every role at that company.
    """
    applied = []
    p = os.path.expanduser(tracker_path)
    if not os.path.isabs(p):          # relative paths live in the data folder
        p = str(DATA / p)
    if not os.path.exists(p):
        return applied
    ci, ri = 0, 1
    with open(p) as f:
        for line in f:
            line = line.strip()
            if not line.startswith("|"):
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            lowered = [c.lower() for c in cells]
            if "company" in lowered:                  # header row: re-map columns
                ci = lowered.index("company")
                ri = lowered.index("role") if "role" in lowered else ci + 1
                continue
            if len(cells) <= max(ci, ri):
                continue
            if all(set(c) <= set("-: ") for c in cells):
                continue
            company = re.sub(r"^[—\-\s]+", "", cells[ci])   # strip leading em-dash markers
            cn = _norm_company(company)
            if not cn or cn.isdigit():
                continue
            role = cells[ri]
            if "unspecified" in role.lower():
                applied.append((cn, _unspecified_role(role)))
            else:
                applied.append((cn, _norm_role(role)))
    return applied

UNKNOWN_ROLE_WORDS = {"intern", "internship", "program", "role", "position"}

def _unspecified_role(role):
    """Role tokens for a tracker cell that mentions "unspecified".

    "Software Engineering Intern (req unspecified)" still names the role; only the req id
    is missing, so it matches SWE-intern postings and nothing else (Google's six rows used
    to block all 73 Google internships, incl. the 2027 FDE intern). "Intern – role
    unspecified in confirmation" names nothing, so it returns None and blocks the company.
    """
    title = re.sub(r"\([^)]*unspecified[^)]*\)", " ", role, flags=re.I)
    title = re.split(r"(?i)[–—-]?\s*\brole unspecified\b", title)[0]
    words = {w for w in re.split(r"[^a-z]+", title.lower()) if w}
    if not words - UNKNOWN_ROLE_WORDS:
        return None
    return _norm_role(title)

def is_tracked(row, applied):
    cn, rt = _norm_company(row["company"]), _norm_role(row["role"])
    for tc, tr in applied:
        if tc != cn:
            continue
        if tr is None:               # tracker row with unknown role: treat as a match
            return True
        if rt == tr:
            return True
        if not rt and not tr:        # both generic (e.g. plain "SWE Intern") at same company
            return True
        if not rt or not tr:         # one generic, one specific -> different positions
            continue
        inter = len(rt & tr)
        # Overlap coefficient handles verbose vs abbreviated titles (MLE vs Machine Learning
        # Engineer); require >=2 shared distinctive tokens to avoid single-word false hits.
        if inter >= 2 and inter / min(len(rt), len(tr)) >= 0.6:
            return True
        if inter / (len(rt | tr)) >= 0.5:   # plain Jaccard as a second net
            return True
    return False

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/preferences.yaml")
    ap.add_argument("--max-age-days", type=float, default=None,
                    help="Only roles posted within this many days (e.g. 1 = past day, 7 = past week).")
    ap.add_argument("--ignore-seen", action="store_true",
                    help="Query mode: don't dedup against seen.json and don't record results. "
                         "Use for ad-hoc 'scan the past day' queries.")
    args = ap.parse_args()
    datadir.require(DATA, MODE)
    prefs = load_yaml(DATA / args.config)

    STATE.mkdir(exist_ok=True)
    seen_path = STATE / "seen.json"
    seen = set(json.loads(seen_path.read_text())) if seen_path.exists() else set()

    # Tracker is the source of truth for already-applied / already-drafted positions
    # (covers manual applications and the inbox sweep). Filter them out at scan time.
    # tracker_path = authoritative submitted applications (wiki/career); packages_tracker_path
    # = tailored packages (wiki/my-work/career). Read both.
    applied = []
    for key in ("tracker_path", "packages_tracker_path"):
        if prefs.get(key):
            applied += load_applied(prefs[key])

    new_rows, scanned, passed, aged_out, tracked = [], 0, 0, 0, 0
    for src in prefs["sources"].get("github_repos", []):
        md = fetch(src["repo"], src.get("branch", "main"), src.get("file", "README.md"))
        rows = parse_table(md)
        if not rows and "<td" in md:      # HTML-table repos (e.g. SimplifyJobs)
            rows = parse_html_table(md)
        for row in rows:
            scanned += 1
            if not matches(row, prefs):
                continue
            if applied and is_tracked(row, applied):
                tracked += 1
                continue
            if args.max_age_days is not None:
                # Unknown age is excluded from an explicit time window.
                if row["age_days"] is None or row["age_days"] > args.max_age_days:
                    aged_out += 1
                    continue
            passed += 1
            h = row_hash(row)
            if not args.ignore_seen and h in seen:
                continue
            row["hash"] = h
            row["source"] = src["repo"]
            new_rows.append(row)
            seen.add(h)

    for src in prefs["sources"].get("github_issues", []):
        try:
            rows = parse_issues(src["repo"], src)
        except Exception as e:
            print(f"# WARN issues {src['repo']}: {e}", file=sys.stderr)
            continue
        for row in rows:
            scanned += 1
            if not matches(row, prefs):
                continue
            if applied and is_tracked(row, applied):
                tracked += 1
                continue
            if args.max_age_days is not None and row["age_days"] > args.max_age_days:
                aged_out += 1
                continue
            passed += 1
            h = row_hash(row)
            if not args.ignore_seen and h in seen:
                continue
            row["hash"] = h
            row["source"] = f"{src['repo']} (pending issue)"
            new_rows.append(row)
            seen.add(h)

    for src in prefs["sources"].get("web_sources", []):
        try:
            rows = parse_ecr(fetch_url(src["url"]), src)
        except Exception as e:
            print(f"# WARN {src.get('name', src['url'])}: {e}", file=sys.stderr)
            continue
        for row in rows:
            scanned += 1
            if not matches(row, prefs):
                continue
            if applied and is_tracked(row, applied):
                tracked += 1
                continue
            if args.max_age_days is not None:
                if row["age_days"] is None or row["age_days"] > args.max_age_days:
                    aged_out += 1
                    continue
            passed += 1
            h = row_hash(row)
            if not args.ignore_seen and h in seen:
                continue
            row["hash"] = h
            row["source"] = src.get("name", src["url"])
            row.pop("_track_ok", None)
            row.pop("_strict_loc", None)
            new_rows.append(row)
            seen.add(h)

    if not args.ignore_seen:
        seen_path.write_text(json.dumps(sorted(seen)))
        with open(STATE / "queue.jsonl", "a") as f:
            for row in new_rows:
                f.write(json.dumps(row) + "\n")

    print(json.dumps({"scanned": scanned, "passed_filters": passed,
                      "already_tracked": tracked, "aged_out": aged_out,
                      "new": len(new_rows), "max_age_days": args.max_age_days,
                      "new_rows": new_rows}, indent=2))

if __name__ == "__main__":
    main()
