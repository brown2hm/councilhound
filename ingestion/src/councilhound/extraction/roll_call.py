"""Hold an extracted roll call to the sentence of the record it came from.

County minutes and Board summaries record votes by exception: a tally and
the members named as opposed, abstaining, recused or absent ("... failed by
a vote of 3-8-1. Chair Niedzielski-Eichner, Commissioners Sargeant, Spain,
Hancock, ... voted in opposition. Commissioner Thomas abstained."). The
model fills a breakdown for every member, and now and then moves a named
dissenter to the wrong member (Mar 25 2026: Hancock seconded the amendment,
so it counted him yes, and gave his no to someone else). It also copies the
tally sentence verbatim (votes[].tally_text); `reconcile` reads the names
in that sentence and makes the breakdown agree with them: named members get
the cast the sentence gives, and members the model marked no/abstain whom
the sentence's list for that cast leaves out go back to yes.
"""
from __future__ import annotations

import re

# what a sentence names its members as, in the record's words
CASTS = (
    ("no", re.compile(r"voted in opposition|voted against|voting nay|voted nay|voted no|opposed\b", re.I)),
    ("abstain", re.compile(r"abstain|recus", re.I)),
    ("absent", re.compile(r"absent|not present for the vote", re.I)),
)
_TITLES = {"chair", "chairman", "vice", "commissioner", "commissioners", "supervisor",
           "supervisors", "member", "members", "mr", "ms", "mrs", "dr", "and", "the", "from",
           "was", "were", "being", "voted", "voting", "meeting", "vote", "of", "in", "himself",
           "herself", "themselves", "opposition", "abstained", "abstaining", "absent", "recused",
           "nay", "no", "not", "present", "for", "against", "opposed", "a", "by", "motion",
           "carried", "failed", "passed", "which", "seconded"}


def _sentences(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text or "")
    return [s for s in re.split(r"(?<=[.;])\s+", text) if s.strip()]


def _key_for(surname: str, keys: list[str]) -> str | None:
    hits = [k for k in keys if re.sub(r"[.,]", "", k).split()[-1].lower() == surname.lower()]
    return hits[0] if len(hits) == 1 else None


def reconcile(breakdown: dict[str, str], tally_text: str | None) -> dict[str, str]:
    """The breakdown, corrected to the names the tally sentence gives."""
    if not breakdown or not tally_text:
        return breakdown
    keys = list(breakdown)
    named: dict[str, dict[str, str]] = {}   # cast -> {key: cast}
    for sentence in _sentences(tally_text):
        # each name belongs to the first cast phrase after it ("Supervisor
        # Herrity voting NAY, Supervisor Smith being absent")
        marks = sorted((m.start(), cast) for cast, rx in CASTS for m in rx.finditer(sentence))
        if not marks:
            continue
        # names before the tally ("Commissioner Landgraf moved ..., which
        # carried by a vote of 10-1, ...") are movers, not exceptions
        tally = list(re.finditer(r"by a vote of [\w-]+", sentence, re.I))
        start = tally[-1].end() if tally else 0
        for m in re.finditer(r"[A-Z][A-Za-z'’]+(?:-[A-Z][A-Za-z'’]+)?", sentence):
            if m.start() < start or m.group(0).lower() in _TITLES:
                continue
            cast = next((c for pos, c in marks if pos > m.start()), None)
            key = _key_for(m.group(0), keys) if cast else None
            if key:
                named.setdefault(cast, {})[key] = cast
    if not named:
        return breakdown
    out = dict(breakdown)
    for cast, members in named.items():
        if not members:
            continue  # names we could not place: trust the model
        for k, v in breakdown.items():
            if v == cast and k not in members and cast != "absent":
                out[k] = "yes"
        out.update(members)
    return out
