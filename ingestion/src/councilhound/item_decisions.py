"""One decision per agenda item (`item_decisions`), and each motion's
direction (`votes.motion_direction`).

A motion's result says whether the motion carried, not what the body did.
A carried motion to deny is a denial (the City's Gallery at City Center,
Dec 8 2026, read "Passed 4-2" with a green check); a failed amendment
before a carried main motion leaves the item approved (the County's FY 2026
Carryover Review read "Failed" under "Approved"). Every page, email and Ask
tool reads the item's decision from here instead of its first vote.

The rule, deterministic and stated in `rule` on each row:
  1. Each motion gets a direction from its wording: approve, deny, defer,
     withdraw, amend (amendments, substitutes), side (reconsider, table,
     call the question), procedural (minutes, closed session, adjourn).
  2. The deciding motion is the last carried main motion (not amend/side),
     else the first main motion, else the first motion. (Same rule as the
     vote-display branch's api/app/motions.py.)
  3. Its outcome: carried deny -> denied; carried defer, or a 'deferred'
     result -> deferred; carried withdraw -> withdrawn; other carried ->
     approved; not carried -> failed.
  4. An item with no vote takes the annotated agenda's outcome wording when
     it opens with one ("Approved.", "Deferred to Feb 3", "Administratively
     moved to ..."), source 'agenda'; otherwise outcome 'none'.

`kind` sorts substantive items above ceremony (finding 9: Board meetings led
with proclamations): procedural, ceremonial, land_use, budget, ordinance,
contract, appointment, other — first match on the item title, then on the
deciding motion's wording.
"""
from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from councilhound.cases import _SINGLE as CASE_NUMBER
from councilhound.db.models import AgendaItem, ItemDecision, Meeting, Vote

log = logging.getLogger(__name__)

# --- motion direction ----------------------------------------------------

_LEAD = r"^\s*(?:(?:a\s+)?motion\s+(?:was\s+made\s+)?to\s+|moved\s+to\s+|move\s+to\s+)?"
_RECOMMEND = r"(?:recommend(?:ed|s|ing)?\s+(?:that\s+)?(?:(?:the\s+)?(?:city\s+council|council|board(?:\s+of\s+supervisors)?)\s+)?)?"
_AMEND = re.compile(_LEAD + r"(?:amend\b|amendment|substitute|friendly amendment|"
                    r"accept (?:the|a) friendly amendment)", re.I)
_SIDE = re.compile(_LEAD + r"(?:reconsider|table\b|lay on the table|call the question|"
                   r"suspend the rules|waive (?:the )?(?:second|2nd) reading)", re.I)
_DENY = re.compile(_LEAD + _RECOMMEND + r"(?:deny|denial|disapprov\w*|reject\w*)", re.I)
_DEFER = re.compile(_LEAD + _RECOMMEND + r"(?:defer\w*|postpone\w*|continue\s+(?:the\s+)?"
                    r"(?:public\s+hearing|item|decision|consideration|matter)\b.*\bto\b)", re.I)
_WITHDRAW = re.compile(_LEAD + r"(?:accept\s+(?:the\s+)?withdrawal|withdraw\w*)", re.I)
_PROCEDURAL = re.compile(
    _LEAD + r"(?:(?:approve|adopt)\s+(?:the\s+)?(?:\w+\s+){0,4}(?:minutes|agenda\b)|"
    r"(?:approve\s+)?remote\s+participation|recess|adjourn|close\s+the\s+(?:\w+\s+)?meeting|"
    r"(?:go\s+into|convene\s+in|enter)\s+closed\s+session|certify\b|call\s+to\s+order)", re.I)

MAIN_DIRECTIONS = ("approve", "deny", "defer", "withdraw", "procedural", "other")


def motion_direction(description: str | None) -> str:
    """approve|deny|defer|withdraw|amend|side|procedural|other from a
    motion's wording. 'other' is a motion that is plainly an action but
    names no verb this list knows; it counts as a main motion."""
    d = description or ""
    if not d.strip():
        return "other"
    for direction, pattern in (("amend", _AMEND), ("side", _SIDE), ("deny", _DENY),
                               ("defer", _DEFER), ("withdraw", _WITHDRAW),
                               ("procedural", _PROCEDURAL)):
        if pattern.search(d):
            return direction
    return "approve" if re.search(
        r"\b(approv\w*|adopt\w*|authoriz\w*|appoint\w*|elect\w*|endors\w*|accept\w*|"
        r"concur\w*|proclaim\w*|direct\w*|enact\w*|award\w*|ratif\w*|grant\w*|"
        r"recommend\w*|support\w*|confirm\w*|proceed\w*|amending)\b", d, re.I) else "other"


# --- deciding motion and outcome -----------------------------------------

def deciding_index(motions: list[tuple[str | None, str]]) -> int | None:
    """Index of the deciding motion among (result, direction) pairs in the
    order taken: the last carried main motion, else the first main motion,
    else the first motion."""
    if not motions:
        return None
    main = [i for i, (_, d) in enumerate(motions) if d in MAIN_DIRECTIONS]
    pool = main or list(range(len(motions)))
    carried = [i for i in pool if motions[i][0] == "passed"]
    return carried[-1] if carried else pool[0]


def outcome_of(result: str | None, direction: str) -> str:
    if result == "deferred":
        return "deferred"
    if result != "passed":
        return "failed"
    return {"deny": "denied", "defer": "deferred", "withdraw": "withdrawn"}.get(direction,
                                                                               "approved")


_AGENDA_OUTCOME = (
    ("approved", re.compile(r"^\s*(approved|adopted|passed|carried|enacted|granted)\b", re.I)),
    ("denied", re.compile(r"^\s*(denied|disapproved|rejected)\b", re.I)),
    ("deferred", re.compile(r"^\s*(deferred|postponed|continued\s+to|"
                            r"administratively\s+moved|moved\s+to)\b", re.I)),
    ("withdrawn", re.compile(r"^\s*withdrawn\b", re.I)),
    ("heard", re.compile(r"^\s*(public hearing held|held|done|received|presented|"
                         r"proclamation issued)\b", re.I)),
)


def agenda_outcome(text: str | None) -> str | None:
    """The outcome an annotated agenda's wording opens with, or None.
    'Scheduled for public hearing ...' and narrative summaries open with
    nothing this recognizes, which is the point: no guessing."""
    for outcome, pattern in _AGENDA_OUTCOME:
        if pattern.search(text or ""):
            return outcome
    return None


# --- item kind -----------------------------------------------------------

_KINDS = (
    ("ceremonial", re.compile(
        r"\b(proclamation|proclaim|recogni[sz]\w*|commend\w*|honor\w*|tribute|anniversary|"
        r"moment of silence|retirement|awareness (?:week|month|day)|heritage month|"
        r"(?:week|month|day)\s*(?:\(|,|$)|presentation of|celebrat\w+)", re.I)),
    ("land_use", re.compile(
        r"\b(rezon\w*|special exception|special use permit|special permit|site plan|"
        r"subdivision|variance|proffer\w*|development plan|comprehensive plan|plan amendment|"
        r"zoning|land use|vacat\w+ and abandon|abandonment|SSPA)\b", re.I)),
    ("budget", re.compile(
        r"\b(budget|appropriation|carryover|capital improvement|tax rate|fiscal year|"
        r"supplemental appropriation|bond)\b", re.I)),
    ("ordinance", re.compile(r"\b(ordinance|code of the (?:city|county)|chapter \d+)\b", re.I)),
    ("contract", re.compile(
        r"\b(contract|agreement|memorandum of understanding|MOU|lease|purchas\w+|"
        r"procurement|grant)\b", re.I)),
    ("appointment", re.compile(
        r"\b(appoint\w*|reappoint\w*|nominat\w*|election of|elect\w* .* (?:chair|vice))\b", re.I)),
)


# agenda furniture as an item kind. Narrower than procedural.py's topic-noise
# list on purpose: that list also hides proclamations and appointments from
# topic rankings, but as items those are 'ceremonial' and 'appointment'.
_ITEM_PROCEDURAL = re.compile(
    r"\b(personnel matters?|closed (?:session|meeting)|remote participation|"
    r"electronic participation|(?:approval|adoption) of (?:the )?(?:minutes|agenda)|minutes|"
    r"roll call|call to order|pledge of allegiance|adjournment|moment of silence|"
    r"americans with disabilities act)\b", re.I)


def _text_kind(text: str) -> str | None:
    if not text.strip():
        return None
    if _ITEM_PROCEDURAL.search(text) or _PROCEDURAL.search(text):
        return "procedural"
    if CASE_NUMBER.search(text):
        return "land_use"
    for kind, pattern in _KINDS:
        if pattern.search(text):
            return kind
    return None


# when an item's kind comes from its motions, the most substantive one wins:
# a "Board Matters" bundle with a proclamation and a real directive is not
# ceremony
_SUBSTANCE = ("land_use", "budget", "ordinance", "contract", "appointment", "other",
              "ceremonial", "procedural")


def item_kind(title: str | None, motions: list[str | None] | str | None = None) -> str:
    """The item's kind from its title when the title says; otherwise the
    most substantive kind among ALL its motions (a motion naming no kind
    counts as 'other'), so one proclamation in a bundle of motions never
    sinks the bundle."""
    kind = _text_kind(title or "")
    if kind:
        return kind
    if isinstance(motions, str) or motions is None:
        motions = [motions]
    kinds = [_text_kind(m or "") or "other" for m in motions if (m or "").strip()]
    if not kinds:
        return "other"
    return min(kinds, key=_SUBSTANCE.index)


# --- sync ----------------------------------------------------------------

def decide(item_title: str | None, item_outcome: str | None,
           votes: list[tuple[int, str | None, str | None, str | None]]) -> dict:
    """The decision row for one item from its votes, (id, result,
    description, source) in the order taken."""
    directions = [motion_direction(desc) for _, _, desc, _ in votes]
    idx = deciding_index([(r, d) for (_, r, _, _), d in zip(votes, directions)])
    if idx is not None:
        vote_id, result, desc, source = votes[idx]
        outcome = outcome_of(result, directions[idx])
        rule = (f"motion {idx + 1} of {len(votes)} decides ({directions[idx]}, {result})"
                + ("; earlier/other motions: " + ", ".join(
                    f"{d}/{r}" for i, ((_, r, _, _), d) in enumerate(zip(votes, directions))
                    if i != idx) if len(votes) > 1 else ""))
        return {"outcome": outcome, "deciding_vote_id": vote_id, "direction": directions[idx],
                "kind": item_kind(item_title, [v[2] for v in votes]),
                "source": "recording" if source == "recording" else "official",
                "motions": len(votes), "rule": rule}
    from_agenda = agenda_outcome(item_outcome)
    return {"outcome": from_agenda or "none", "deciding_vote_id": None, "direction": None,
            "kind": item_kind(item_title), "source": "agenda" if from_agenda else "none",
            "motions": 0,
            "rule": "no vote; outcome wording on the agenda" if from_agenda else "no vote"}


def sync_item_decisions(session: Session) -> dict:
    """Rebuild votes.motion_direction and item_decisions."""
    votes = session.execute(
        select(Vote.id, Vote.agenda_item_id, Vote.motion_result, Vote.description, Vote.source)
        .order_by(Vote.start_seconds.nulls_last(), Vote.id)).all()
    by_item: dict[int, list] = defaultdict(list)
    for vote_id, item_id, result, desc, source in votes:
        session.execute(update(Vote).where(Vote.id == vote_id)
                        .values(motion_direction=motion_direction(desc)))
        if item_id is not None:
            by_item[item_id].append((vote_id, result, desc, source))

    session.execute(delete(ItemDecision))
    outcomes: Counter = Counter()
    items = session.execute(
        select(AgendaItem.id, AgendaItem.meeting_id, AgendaItem.title, AgendaItem.outcome,
               Meeting.meeting_date)
        .join(Meeting, Meeting.id == AgendaItem.meeting_id)).all()
    for item_id, meeting_id, title, outcome_text, when in items:
        d = decide(title, outcome_text, by_item.get(item_id, []))
        session.add(ItemDecision(agenda_item_id=item_id, meeting_id=meeting_id,
                                 meeting_date=when, **d))
        outcomes[d["outcome"]] += 1
    session.flush()
    result = {"votes": len(votes), "items": len(items), **dict(outcomes),
              "loose_votes": sum(1 for v in votes if v[1] is None)}
    log.info("item_decisions: %s", result)
    return result
