"""What an agenda item decided, read from its motions.

A motion's result says whether the motion carried, not what the body did:
a motion to deny that carries is a denial, and an item whose amendment
failed before the main motion passed was approved. Pages that put one mark
beside an item read it from here, so a denied project never shows a green
check and an approved budget never shows a red cross."""
import re

# side motions on an item: they do not decide it when a main motion exists
_SIDE = re.compile(
    r"^\s*(?:motion\s+to\s+)?(?:amendment|amend\b|substitute|friendly amendment|"
    r"reconsider|table\b|call the question)", re.I)
# a carried motion whose effect is a denial or a deferral
_DENY = re.compile(r"^\s*(?:motion\s+to\s+)?(?:recommend(?:ed|s)?\s+)?(?:deny|denial|disapprov)", re.I)
_DEFER = re.compile(r"^\s*(?:motion\s+to\s+)?(?:recommend(?:ed|s)?\s+)?(?:defer|postpone)", re.I)


def primary_index(motions: list[tuple[str | None, str | None]]) -> int | None:
    """Index of the motion that decides the item, from (result, description)
    pairs in the order they were taken: the last carried main motion, else
    the first main motion, else the first motion."""
    if not motions:
        return None
    main = [i for i, (_, desc) in enumerate(motions) if not _SIDE.match(desc or "")]
    pool = main or list(range(len(motions)))
    carried = [i for i in pool if motions[i][0] == "passed"]
    return carried[-1] if carried else pool[0]


def decision(result: str | None, description: str | None) -> str | None:
    """The item's decision from its deciding motion: 'denied' or 'deferred'
    for a carried motion to deny or defer, else the motion's own result."""
    if result == "passed":
        if _DENY.match(description or ""):
            return "denied"
        if _DEFER.match(description or ""):
            return "deferred"
    return result
