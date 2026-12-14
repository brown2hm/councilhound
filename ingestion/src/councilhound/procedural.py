"""
Procedural topics: agenda furniture the extractor tracks as a topic because
it recurs at nearly every meeting (closed-session personnel matters, the
remote-attendance motion, the minutes), but which is never the news. They
keep their pages and stay searchable; they are left out of rankings and
feeds, where sheer recurrence would otherwise put them first ("Personnel
Matters" was the most active topic in the directory, Nov 2026).

The jurisdiction adds its own: the meeting venue and the names of its
districts count as furniture when they are a topic's whole name.
"""
import re

_EDGE_L = r"(^|[^a-z])"
_EDGE_R = r"($|[^a-z])"

# Words that make an agenda line furniture wherever they appear in a topic's
# name. Observances and standing notices joined the procedural list after the
# County's first month live (Dec 2026): "Americans with Disabilities Act" (the
# agenda's accommodation notice, 18 updates) and "Moment of Silence" (11) were
# among its most active topics.
_GENERIC = (
    r"(personnel matters?"
    r"|closed (session|meeting)"
    r"|remote participation"
    r"|electronic participation"
    r"|(approval|adoption) of (the )?(minutes|agenda)"
    r"|minutes"
    r"|consent agenda"
    r"|roll call"
    r"|call to order"
    r"|pledge of allegiance"
    r"|adjournment"
    r"|moment of silence"
    r"|americans with disabilities act"
    r"|proclamations?"
    r"|heritage month"
    r"|awareness (day|week|month)"
    r"|(boards?,? (and|&) commissions?|board) (appointments?|interviews?)"
    r"|appointments? to (boards?|commissions?))"
)


# Furniture only as a topic's whole name, in any jurisdiction: an application
# type is not a matter ("Special Use Permit" was shown as "denied" after one
# project's permit was, Dec 2026), and a room or a standing agenda heading is
# not a place or a programme. "Old Town Small Area Plan" and "Special Use
# Permit for 10230 Antietam" are untouched.
_GENERIC_WHOLE = [
    r"special use permits?", r"special exceptions?", r"certificates? of appropriateness",
    r"rezonings?", r"master plan", r"general fund", r"committee meetings?",
    r"work session room [0-9]+", r"general assembly activities",
]


def _whole_name_terms(cfg) -> list[str]:
    """Names that are furniture only as a topic's whole name, read from the
    jurisdiction: the meeting venue (display.boilerplate_terms, "City Hall";
    "City Hall EV chargers" is still news) and the districts its members
    represent ("Mason District" is where a case sits, never what happened:
    it was the County's most active topic, Dec 2026)."""
    if cfg is None:
        return []
    terms = [re.escape(t.strip().lower()) for t in cfg.display.boilerplate_terms if t.strip()]
    districts: set[str] = set()
    for body in cfg.bodies:
        for m in (body.roster.static if body.roster else []):
            d = (m.district or "").strip().lower()
            if d and d.replace("-", " ") not in ("at large", "citywide", "countywide"):
                districts.add(d)
    terms += [re.escape(d) + r"( magisterial| supervisor(ial|y))? district" for d in sorted(districts)]
    return terms


def topic_noise_pattern(cfg=None) -> str:
    """The procedural-topic pattern for a jurisdiction. Written without \\b
    or non-capturing groups so the same string works in Python and in
    Postgres (`~*`)."""
    pattern = _EDGE_L + _GENERIC + _EDGE_R
    whole = _GENERIC_WHOLE + _whole_name_terms(cfg)
    if whole:
        pattern = "(" + pattern + r")|(^\s*(the )?(" + "|".join(whole) + r")\s*$)"
    return pattern


def _current_config():
    try:
        from councilhound.config import JURISDICTION
    except Exception:  # pragma: no cover - a bare import without a jurisdiction
        return None
    return JURISDICTION


PROCEDURAL_TOPIC_PATTERN = topic_noise_pattern(_current_config())

_PROCEDURAL_TOPIC = re.compile(PROCEDURAL_TOPIC_PATTERN, re.I)

# Never a topic at all: the extractor drops these names instead of filing an
# update under them. Narrower than the list above on purpose: a proclamation
# or a venue can be real news once in a while, a notice or a district cannot.
_NOT_A_TOPIC_GENERIC = re.compile(
    _EDGE_L + r"(moment of silence|americans with disabilities act|roll call|call to order"
    r"|pledge of allegiance|adjournment)" + _EDGE_R, re.I)


def _district_names(cfg) -> re.Pattern | None:
    terms = [t for t in _whole_name_terms(cfg) if "district" in t]
    return re.compile(r"^\s*(the )?(" + "|".join(terms) + r")\s*$", re.I) if terms else None


_NOT_A_TOPIC_DISTRICT = _district_names(_current_config())


# An update that says nothing happened cannot be what moved a status: the
# structuring pass sometimes files a topic under the consent item with the
# status it reached later in the same meeting, and a work-session discussion
# ("Council discussed X during the work session; no action was taken.") often
# carries a status the extractor guessed. Either phrasing, at the start of the
# update or after the discussion it summarizes.
_NO_ACTION = re.compile(
    r"^\s*(\[[^\]]*\]\s*)?no (formal |specific )?action (specific|was taken|taken)"
    r"|\bno (formal |further )?action (was |has been )?taken\b"
    r"|\btook no (formal )?action\b", re.I)


def is_procedural_topic(name: str | None) -> bool:
    return bool(name) and _PROCEDURAL_TOPIC.search(name) is not None


def is_not_a_topic(name: str | None) -> bool:
    """Agenda furniture the structuring pass should not turn into a topic at
    all: a standing notice, a ceremony, the roll call, a bare district name."""
    if not name:
        return False
    if _NOT_A_TOPIC_GENERIC.search(name):
        return True
    return _NOT_A_TOPIC_DISTRICT is not None and _NOT_A_TOPIC_DISTRICT.search(name) is not None


def says_no_action(update_text: str | None) -> bool:
    return bool(update_text) and _NO_ACTION.search(update_text) is not None
