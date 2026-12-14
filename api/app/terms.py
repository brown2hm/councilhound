"""When a member's seat is next decided: the body's pinned term schedule
(jurisdictions/<slug>.yaml bodies[].terms) read for one person, with any
per-seat override. Shared by the members routes and /ask so both state
the same dates from the same source."""
import datetime

from app import results
from councilhound.bodies import REGISTRY
from councilhound.entities import display_name
from councilhound.people import last_name

# the City's official sample ballot for November 3 2026, cited by the
# candidate sources in /ask
_BALLOT = ("https://www.fairfaxva.gov/files/assets/city/v/1/elections/documents/"
           "sample-ballots/sample-ballot-nov2026-full.pdf")


def schedule(body_key: str):
    """The body's pinned Terms from the jurisdiction config, or None."""
    body = REGISTRY.bodies.get(body_key)
    return body.terms if body else None


def _seat(seats, name: str | None):
    """The seat entry for this member: by display name (initials dropped,
    so "Rachel McQuillen" finds "Rachel M. McQuillen"), else by last name
    when only one seat has it (the County PC has two Thomases)."""
    if not name:
        return None
    exact = [s for s in seats if display_name(s.name).lower() == display_name(name).lower()]
    if exact:
        return exact[0]
    by_last = [s for s in seats if last_name(s.name).lower() == last_name(name).lower()]
    return by_last[0] if len(by_last) == 1 else None


def term_for(body_key: str | None, name: str | None,
             today: datetime.date | None = None) -> dict | None:
    """{selection, appointed_by, term_years, term_ends, next_election,
    on_ballot, seats_up, note, source, verified} for this member, or None
    when the body has no pinned schedule."""
    body = REGISTRY.bodies.get(body_key or "")
    terms = body.terms if body else None
    if terms is None:
        return None
    today = today or datetime.date.today()
    seat = _seat(terms.members, name)
    term_ends = (seat.term_ends if seat and seat.term_ends else terms.term_ends)
    next_election = terms.next_election if terms.selection == "elected" else None
    if next_election and next_election < today:
        next_election = None  # the pinned election has passed; the schedule needs re-checking
    # on_ballot is about the pinned ballot while it is still ahead; once it is
    # decided the seat's note says how it came out
    ballot_ahead = bool(terms.ballot_date and terms.ballot_date >= today)
    return {
        "body": body.key,
        "body_label": body.label,
        "selection": terms.selection,
        "appointed_by": terms.appointed_by,
        "term_years": terms.term_years,
        "staggered": terms.staggered,
        "term_ends": term_ends.isoformat() if term_ends else None,
        "next_election": next_election.isoformat() if next_election else None,
        "on_ballot": seat.on_ballot if seat and ballot_ahead else None,
        "ballot_date": terms.ballot_date.isoformat() if terms.ballot_date else None,
        "seats_up": terms.seats_up,
        "note": " ".join(n for n in (terms.note, seat.note if seat else None) if n) or None,
        # this member's own line (how the last election went for them, when
        # they were appointed), without the body-wide note
        "seat_note": seat.note if seat else None,
        "source": terms.source,
        "verified": terms.verified.isoformat(),
    }


def decided(terms) -> list[dict]:
    """Each contest on the body's pinned ballot with its result: who was
    elected and the count's status. Empty when no result is on file."""
    out = []
    for c in terms.candidates:
        r = next((r for r in results.RESULTS.values()
                  if {n for n, _ in r.votes} == set(c.names)), None)
        if r is None or terms.ballot_date != results.ELECTION_DAY:
            continue
        out.append({"contest": c.contest, "seats": r.seats, "elected": r.winners(),
                    "status": results.STATUS, "as_of": results.AS_OF.isoformat(),
                    "source": results.SOURCE})
    return out


def body_terms(body_key: str, today: datetime.date | None = None) -> dict | None:
    """The body-wide schedule, with the official candidate list while the
    ballot is ahead and who was elected once it is decided."""
    body = REGISTRY.bodies.get(body_key)
    if body is None or body.terms is None:
        return None
    terms = body.terms
    today = today or datetime.date.today()
    out = term_for(body_key, None, today)
    ahead = bool(terms.ballot_date and terms.ballot_date >= today)
    out["candidates"] = ([{"contest": c.contest, "names": list(c.names)}
                          for c in terms.candidates] if ahead else [])
    out["decided"] = [] if ahead else decided(terms)
    out["seats"] = [
        {"name": s.name, "term_ends": s.term_ends.isoformat() if s.term_ends else None,
         "on_ballot": s.on_ballot, "note": s.note}
        for s in body.terms.members
    ]
    return out


def describe(term: dict) -> str:
    """One plain sentence-set for a prompt source."""
    parts = []
    if term["selection"] == "elected":
        parts.append(f"Elected to the {term['body_label']}"
                     + (f" for {term['term_years']}-year terms" if term["term_years"] else "")
                     + (" (staggered)" if term["staggered"] else "") + ".")
    else:
        parts.append(f"Appointed to the {term['body_label']}"
                     + (f" by the {term['appointed_by']}" if term["appointed_by"] else "")
                     + (f" for {term['term_years']}-year terms" if term["term_years"] else "") + ".")
    if term["term_ends"]:
        parts.append(f"Current term ends {term['term_ends']}.")
    if term["next_election"]:
        parts.append(f"Next election: {term['next_election']}"
                     + (f" ({term['seats_up']})" if term["seats_up"] else "") + ".")
    if term["on_ballot"] is True:
        parts.append(f"On the ballot on {term['ballot_date']}.")
    elif term["on_ballot"] is False:
        parts.append(f"Not on the ballot on {term['ballot_date']}.")
    for d in term.get("decided") or ():
        parts.append(f"Elected on {term['ballot_date']} for {d['contest'].split(' (')[0]} ({d['status']} results "
                     f"as of {d['as_of'][:10]}, {results.PUBLISHER}): " + ", ".join(d["elected"])
                     + f". {'They take' if len(d['elected']) > 1 else 'Takes'} office for the new term; "
                     "sitting members serve until their current term ends.")
    if term["note"]:
        parts.append(term["note"])
    parts.append(f"(Schedule checked {term['verified']} against {term['source']}.)")
    return " ".join(parts)
