"""Companion zoning cases: one development, several case numbers.

A County development is filed as a bundle — a rezoning with its final
development plan (RZ + FDP), or a proffer amendment with its conceptual and
final plan amendments (PCA + CDPA + FDPA), often with a PCA or SEA that
only deletes land from an older approval. The PLUS layer lists each case
as its own record, so the map feed showed Scotts Run three times. This
module tells which cases belong together, from what the records already
hold (no model calls, no extra columns):

- the same case number core ("2014-MA-023" in PCA-, CDPA- and FDPA-2014-
  MA-023) for the same applicant, a kilometre apart at most; or
- the same applicant, a few hundred metres apart, whose status was last
  set on the same day or whose descriptions are the same text (the land-
  deletion PCAs and SEAs that ride along with a rezoning).

"The same applicant" compares names with corporate words and roman
numerals dropped, so "TPC Freedom I LC" and "TPC Freedom II LC" match, and
"K. Hovnanian at Lincoln Park II, LLC" matches its sister company.

The rule feeds the shared record model: `grouper(session)` is registered
as shared_model.GROUPERS["fairfax_county_va"], so each nightly rebuild
links a bundle's cases to one `projects` row (project_links role lead or
companion). Pages, counts and the map feed read those links. The City's
directory has one record per project already and registers no grouper.
"""
from __future__ import annotations

import math
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from councilhound.db.models import CityProject, ProjectPageSnapshot

# how a group's lead case is picked: the rezoning or special exception the
# Board decides, before the plan amendments that ride along
_LEAD_ORDER = ["rz", "se", "pca", "sea", "cdpa", "cdp", "fdp", "fdpa", "prc", "cpa", "cp"]

_CORP = {
    "llc", "lc", "l", "c", "lp", "llp", "inc", "incorporated", "corp", "corporation", "co",
    "company", "companies", "ltd", "limited", "partnership", "partners", "the", "and", "of",
    "at", "a", "k", "ka", "aka", "et", "al", "i", "ii", "iii", "iv", "v", "vi", "vii",
    "viii", "ix", "x", "owner", "owners", "holdings", "group", "trust", "trustee", "trustees",
    "va", "virginia",
}

SAME_CORE_METRES = 1000
NEARBY_METRES = 300
APPLICANT_OVERLAP = 0.6


def _tokens(applicant: str | None) -> frozenset[str]:
    words = re.findall(r"[a-z0-9]+", (applicant or "").lower())
    return frozenset(w for w in words if w not in _CORP and not w.isdigit())


def same_applicant(a: str | None, b: str | None) -> bool:
    """Most of the shorter name's words appear in the longer one."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    return len(ta & tb) / min(len(ta), len(tb)) >= APPLICANT_OVERLAP


def case_prefix(slug: str) -> str:
    return (slug or "").split("-", 1)[0]


def case_core(slug: str) -> str | None:
    """The case number without its type and amendment suffix:
    fdpa-2011-pr-011-03-002 -> 2011-pr-011, pca-75-2-016-05 -> 75-2-016."""
    parts = (slug or "").split("-")
    if len(parts) < 4 or not re.fullmatch(r"[a-z]+", parts[0]):
        return None
    return "-".join(parts[1:4])


def _metres(a: CityProject, b: CityProject) -> float | None:
    if None in (a.lat, a.lng, b.lat, b.lng):
        return None
    lat1, lng1, lat2, lng2 = (float(v) for v in (a.lat, a.lng, b.lat, b.lng))
    dy = (lat2 - lat1) * 111_320
    dx = (lng2 - lng1) * 111_320 * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot(dx, dy)


def _description(row: CityProject) -> str | None:
    text = re.sub(r"\s+", " ", (row.description or "").strip().lower())
    return text if len(text) >= 20 else None


def companions(a: CityProject, b: CityProject, status_dates: dict[int, str | None]) -> bool:
    """Whether two case records are parts of one development."""
    if not same_applicant(a.applicant, b.applicant):
        return False
    distance = _metres(a, b)
    core_a, core_b = case_core(a.external_slug), case_core(b.external_slug)
    if core_a and core_a == core_b and (distance is None or distance <= SAME_CORE_METRES):
        return True
    if distance is None or distance > NEARBY_METRES:
        return False
    day_a, day_b = status_dates.get(a.id), status_dates.get(b.id)
    if day_a and day_a == day_b:
        return True
    desc_a = _description(a)
    return desc_a is not None and desc_a == _description(b)


def lead_rank(row: CityProject) -> tuple[int, str]:
    prefix = case_prefix(row.external_slug)
    rank = _LEAD_ORDER.index(prefix) if prefix in _LEAD_ORDER else len(_LEAD_ORDER)
    return rank, row.external_slug


def group_cases(rows: list[CityProject], snapshots: dict[int, ProjectPageSnapshot]) -> dict[int, int]:
    """{project id: its group's lead project id} for the given case rows.
    A case with no companion leads its own group of one."""
    status_dates = {r.id: ((snapshots.get(r.id).sections or {}).get("status_date")
                           if snapshots.get(r.id) else None) for r in rows}
    parent = {r.id: r.id for r in rows}

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    # only rows that share an applicant word can be companions: bucket by
    # word so ~300 cases don't need 45,000 comparisons
    by_word: dict[str, list[CityProject]] = {}
    for r in rows:
        for w in _tokens(r.applicant):
            by_word.setdefault(w, []).append(r)
    checked: set[tuple[int, int]] = set()
    for bucket in by_word.values():
        for i, a in enumerate(bucket):
            for b in bucket[i + 1:]:
                key = (min(a.id, b.id), max(a.id, b.id))
                if key in checked:
                    continue
                checked.add(key)
                if find(a.id) != find(b.id) and companions(a, b, status_dates):
                    parent[find(a.id)] = find(b.id)

    members: dict[int, list[CityProject]] = {}
    for r in rows:
        members.setdefault(find(r.id), []).append(r)
    lead_of: dict[int, int] = {}
    for group in members.values():
        lead = min(group, key=lead_rank)
        for r in group:
            lead_of[r.id] = lead.id
    return lead_of


def grouper(session: Session) -> dict[int, int]:
    """{city_projects.id: lead id} for every zoning case that has
    companions, for shared_model.sync. Public projects (the County's road
    and building layers) are never grouped."""
    from councilhound.config import JURISDICTION
    from councilhound.scraper.arcgis_projects import public_prefixes

    public = tuple(public_prefixes(JURISDICTION.projects.params))
    rows = [r for r in session.scalars(select(CityProject))
            if not (public and (r.external_slug or "").startswith(public))]
    snaps = {s.city_project_id: s for s in session.scalars(select(ProjectPageSnapshot))}
    return {cp_id: lead for cp_id, lead in group_cases(rows, snaps).items() if cp_id != lead}
