"""The no-fabrication check on a tailored resume: plain string rules against the profile, no model call."""
from __future__ import annotations

import re

from .models import Profile, TailoredResume

# A figure: optional currency, digits, optional unit. Digits glued to a letter (S3, k8s, v1.2) are names, not figures.
_NUM = re.compile(r"(?<![A-Za-z\d.])([$€£])?(\d+(?:,\d{3})*(?:\.\d+)?)\s?((?:%|percent|[x×]|[kmb]|bn|thousand|million|billion)(?![a-z0-9]))?", re.I)
_UNIT = {"percent": "%", "×": "x", "thousand": "k", "million": "m", "billion": "b", "bn": "b"}


def numbers(text: str) -> set[str]:
    """Every figure in the text as a comparable token: "$2 million" -> "$2m", "40 percent" -> "40%", "2,000+" -> "2000"."""
    out = set()
    for money, digits, unit in _NUM.findall(text.replace("**", "")):
        value = digits.replace(",", "")
        if "." in value:
            value = value.rstrip("0").rstrip(".")
        out.add(("$" if money else "") + value + _UNIT.get(unit.lower(), unit.lower()))
    return out


def new_numbers(text: str, sources: list[str]) -> set[str]:
    """Figures in text that appear in none of the sources."""
    return numbers(text) - set().union(*(numbers(s) for s in sources))


def skill_key(skill: str) -> str:
    """Two skills are the same when they match after lowercasing and squeezing whitespace."""
    return " ".join(skill.casefold().split()).strip(" .,;:")


def _clip(text: str, n: int = 80) -> str:
    text = text.replace("**", "")
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def _split_ids(ids: list[str], n: int) -> list[list[str]]:
    """source_bullet_ids is one string per bullet; each may hold comma-joined ids."""
    rows = [[x.strip() for x in s.split(",") if x.strip()] for s in ids]
    return rows + [[]] * (n - len(rows))


def _profile_parts(profile: Profile) -> list[str]:
    parts = [profile.headline, *(x for g in profile.skills for x in g.items)]
    for ed in profile.education:
        parts += [ed.school, ed.degree, ed.gpa, ed.start, ed.end, *ed.details]
    for e in profile.experience:
        parts += [e.title, e.org, e.start, e.end, *e.tech, *(b.text for b in e.bullets)]
    return parts


def check(profile: Profile, t: TailoredResume) -> None:
    """Enforce the rules on t in place; every change is explained in t.warnings."""
    warn = t.warnings.append
    entries = {e.id: e for e in profile.experience}
    kept = []
    for te in t.entries:
        entry = entries.get(te.entry_id)
        if entry is None:
            warn(f"Dropped {len(te.bullets)} bullet(s) listed under an entry that is not in your profile.")
            continue
        own = {b.id: b.text for b in entry.bullets}
        label = entry.title if entry.kind == "project" else entry.org or entry.title
        bullets, cited = [], []
        for text, ids in zip(te.bullets, _split_ids(te.source_bullet_ids, len(te.bullets))):
            mine = [i for i in ids if i in own]
            if not mine:
                warn(f'Dropped "{_clip(text)}" from {label}: it is not based on any of that entry\'s bullets.')
                continue
            extra = new_numbers(text, [own[i] for i in mine])
            reason = ""
            if len(mine) < len(ids):
                reason = "also drew on a bullet from outside that entry"
            elif extra:
                reason = f'adds {", ".join(sorted(extra))} (not in your original)'
            if reason:
                warn(f'{label}: kept your original wording instead of "{_clip(text)}", which {reason}.')
                text, mine = own[mine[0]], mine[:1]
                if text in bullets:      # that original is already on the page
                    continue
            bullets.append(text)
            cited.append(",".join(mine))
        if new_numbers(te.heading, [entry.title, entry.org, *entry.tech, *own.values()]):
            warn(f'{label}: removed the heading "{_clip(te.heading)}", which adds a figure that is not in that entry.')
            te.heading = ""
        if bullets:
            te.bullets, te.source_bullet_ids = bullets, cited
            kept.append(te)
    t.entries = kept

    known = {skill_key(x) for g in profile.skills for x in g.items} | {skill_key(x) for e in profile.experience for x in e.tech}
    for g in t.skills:
        unknown = [x for x in g.items if skill_key(x) not in known]
        if unknown:
            warn(f"Dropped skills that are not in your profile: {', '.join(unknown)}.")
            g.items = [x for x in g.items if x not in unknown]
    t.skills = [g for g in t.skills if g.items]

    extra = new_numbers(t.headline, _profile_parts(profile))
    if extra:
        warn(f'Kept your own headline instead of "{_clip(t.headline)}", which adds {", ".join(sorted(extra))} '
             "(not in your profile).")
        t.headline = profile.headline
