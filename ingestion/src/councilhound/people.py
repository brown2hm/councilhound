"""Member-name helpers shared by the API's members router and the notifier.

Vote breakdowns key members however the source wrote them: the City's
minutes use the last name ("Read": "yes"), the County's Board summaries a
two-word surname ("Sizemore Heizer"), and votes estimated from a recording
or read from a Planning Commission roll call the full name with initials
("Phillip A. Niedzielski-Eichner"). Both sides reduce a name to the same
keys so any of those forms finds the member."""
import re
import unicodedata

_SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}


def _tokens(name: str) -> list[str]:
    """Lowercased name parts without initials, suffixes or punctuation."""
    name = unicodedata.normalize("NFKD", name)
    name = "".join(c for c in name if not unicodedata.combining(c))
    name = re.sub(r"[,.]", " ", name.lower())
    return [t for t in name.split() if len(t) > 1 and t not in _SUFFIXES]


def last_name(name: str) -> str:
    tokens = [t for t in name.replace(",", " ").split()
              if t.lower().rstrip(".") not in _SUFFIXES]
    return tokens[-1] if tokens else ""


def breakdown_key(member: str) -> str:
    """A breakdown key, normalized for comparison with name_keys()."""
    return " ".join(_tokens(member))


def surname_keys(name: str) -> set[str]:
    """The last name, the two-word surname of a three-part name ("Sizemore
    Heizer"), and the final part of a hyphenated one (minutes write
    "Chandler" for Hardy-Chandler)."""
    tokens = _tokens(name)
    if not tokens:
        return set()
    keys = {tokens[-1]}
    if len(tokens) >= 3:
        keys.add(f"{tokens[-2]} {tokens[-1]}")
    if "-" in tokens[-1]:
        keys.add(tokens[-1].rsplit("-", 1)[-1])
    return keys


def name_keys(name: str, ambiguous: set[str] | frozenset[str] = frozenset()) -> set[str]:
    """Every breakdown key that names this person: the full name without
    initials or suffixes, first + last, and the surname keys. Surnames in
    `ambiguous` (two current members share them, like the County Planning
    Commission's two Thomases) are left out; full names still match."""
    tokens = _tokens(name)
    if not tokens:
        return set()
    keys = {" ".join(tokens), f"{tokens[0]} {tokens[-1]}"}
    keys |= surname_keys(name) - {s.lower() for s in ambiguous}
    return keys


def vote_cast_by(breakdown: dict | None, name: str,
                 ambiguous: set[str] | frozenset[str] = frozenset()) -> str | None:
    """The member's recorded vote in a breakdown, by any form of their name."""
    keys = name_keys(name, ambiguous)
    for member, vote in (breakdown or {}).items():
        if breakdown_key(member) in keys:
            return vote
    return None
