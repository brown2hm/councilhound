"""The follow digest, structured and rendered.

`build_briefing` turns a week of the record into four short lists a resident
can scan: what was decided (one entry per agenda item, with the topics it
moved folded in), status changes that weren't a vote, what was only
discussed, and what's coming up. `render` lays every followed thing out as
one email, HTML and plain text, in the site's paper-and-forest style.

Email clients ignore stylesheets and web fonts, so the HTML is tables with
inline styles; colours mirror frontend/lib/tokens.json.
"""
from __future__ import annotations

import datetime
import html as _html
import re
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from councilhound.bodies import BODY_LABELS
from councilhound.changes import recent_changes
from councilhound.config import JURISDICTION, LOCAL_TZ
from councilhound.db.models import AgendaItem, Entity, EntityUpdate, Meeting, UpcomingMeeting, Vote
from councilhound.procedural import is_procedural_topic, says_no_action

_ID = JURISDICTION.identity
# "Fairfax" / "Fairfax County": the subject line's place
_HERE = _ID.short_name.removeprefix("City of ").removeprefix("Town of ")
_PLACE = f"{_ID.short_name}, {_ID.state_abbr}"                  # "City of Fairfax, VA"
_SEAT = {"city": "City Hall", "town": "Town Hall"}.get(_ID.noun, "the Government Center")

# frontend/lib/tokens.json
C = {
    "canvas": "#f7f6f0", "soft": "#f0eee5", "hairline": "#ddd8cb", "ink": "#1c2a22",
    "body": "#3a4740", "muted": "#4e5a52", "forest": "#263d32", "hound": "#a04d2a",
    "strong": "#ded7c6",
    "tint-sage": "#dde6d8", "tint-sage-text": "#24432f",
    "tint-ochre": "#f2e4cc", "tint-ochre-text": "#6a4517",
    "tint-rust": "#f3ddd3", "tint-rust-text": "#7a2f1b",
}
SERIF = "Georgia,'Times New Roman',serif"
SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"

DECISIVE = {"approved", "denied", "completed", "withdrawn", "deferred"}
TOPIC_RANK = {"project": 0, "location": 1, "topic": 2, "case_number": 3, "ordinance": 4, "resolution": 5}
MAX_DECISIONS = 8
MAX_DISCUSSED = 10
MAX_COMING = 8
MAX_LINES = 12


# --------------------------------------------------------------------- text

_LABEL = re.compile(r"^\s*\[[^\]]*\]\s*")
_HEARING_PREFIX = re.compile(
    r"^(public hearing|council action|consideration|discussion)"
    r"( and (council )?(action|consideration))?( on| of)? (the )?(proposed )?", re.I)


def unlabel(text: str | None) -> str:
    """Drop the extractor's leading agenda label: "[11c] Council discussed…"."""
    return _LABEL.sub("", text or "").strip()


def plain_title(title: str) -> str:
    """"Public hearing and Council action on an ordinance to…" → "An ordinance to…"."""
    t = _HEARING_PREFIX.sub("", title.strip())
    return t[:1].upper() + t[1:] if t else title


def clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip(" ,;:") + "…"


def as_date(d) -> datetime.date:
    if isinstance(d, datetime.datetime):
        return d.date()
    if isinstance(d, datetime.date):
        return d
    return datetime.date.fromisoformat(str(d)[:10])


def day(d) -> str:
    """"Tue, Dec 1"."""
    d = as_date(d)
    return f"{d:%a}, {d:%b} {d.day}"


def short_day(d) -> str:
    d = as_date(d)
    return f"{d:%b} {d.day}"


def clock(t: datetime.datetime) -> str:
    return f"{t.hour % 12 or 12}:{t:%M} {'PM' if t.hour >= 12 else 'AM'}".replace(":00 ", " ")


def meeting_name(title: str) -> str:
    """"School Board Regular Meeting" → "School Board"."""
    return re.sub(r"\s+(regular |special )?meeting$", "", title.strip(), flags=re.I) or title


def esc(s: str) -> str:
    return _html.escape(s, quote=True)


# --------------------------------------------------------------------- model

@dataclass
class TopicRef:
    name: str
    url: str
    status: str | None = None
    entity_type: str = "topic"
    text: str = ""


@dataclass
class Decision:
    date: datetime.date
    body: str
    headline: str
    url: str
    result: str          # passed / failed / other motion result
    tally: str           # "4–3"
    split: bool
    dissent: list[str]
    motions: int
    summary: str
    watch: str | None
    also: list[TopicRef] = field(default_factory=list)
    tracked: bool = False  # led by a topic CouncilHound follows, not a bare agenda title


@dataclass
class Coming:
    when: datetime.datetime
    name: str
    url: str


@dataclass
class Briefing:
    since: datetime.date
    until: datetime.date
    decisions: list[Decision]
    changes: list[TopicRef]
    discussed: list[TopicRef]
    coming: list[Coming]

    def empty(self) -> bool:
        return not (self.decisions or self.changes or self.discussed)


@dataclass
class Line:
    date: datetime.date
    text: str
    watch: str | None = None


def _tally(breakdown: dict | None) -> tuple[str, int]:
    casts = list((breakdown or {}).values())
    yes, no = casts.count("yes"), casts.count("no")
    return (f"{yes}–{no}" if casts else ""), no


def build_briefing(session: Session, since: datetime.date, now: datetime.datetime,
                   site: str, watch_url) -> Briefing:
    """One week of the record, in the shape a reader scans."""
    # what moved, keyed to the agenda item that moved it
    moved = recent_changes(session, 7, since=since)
    by_item: dict[tuple[int, str], list[dict]] = defaultdict(list)
    for c in moved:
        if c["agenda_item_label"]:
            by_item[(c["meeting_id"], c["agenda_item_label"])].append(c)
    shown_slugs: set[str] = set()
    decided_items: set[int] = set()

    # decisions: every motion under one agenda item is one decision
    groups: dict[tuple, list] = defaultdict(list)
    for vote, m, item in session.execute(
        select(Vote, Meeting, AgendaItem)
        .join(Meeting, Vote.meeting_id == Meeting.id)
        .outerjoin(AgendaItem, Vote.agenda_item_id == AgendaItem.id)
        .where(Meeting.meeting_date >= since)
        .order_by(Meeting.meeting_date.desc(), Vote.id)
    ):
        title = (item.title if item and item.title else vote.description) or ""
        if not title or is_procedural_topic(title):
            continue
        groups[(m.id, item.id if item else f"v{vote.id}")].append((vote, m, item, title))
        if item:
            decided_items.add(item.id)

    decisions: list[Decision] = []
    for rows in groups.values():
        # the closest motion is the news; the others are counted
        vote, m, item, title = max(rows, key=lambda r: _tally(r[0].vote_breakdown)[1])
        tally, noes = _tally(vote.vote_breakdown)
        topics = by_item.get((m.id, item.label), []) if item else []
        topics = sorted(topics, key=lambda c: (TOPIC_RANK.get(c["entity_type"], 9),
                                               c["to_status"] not in DECISIVE, len(c["name"])))
        lead = topics[0] if topics else None
        headline = lead["name"] if lead else clip(plain_title(title), 110)
        if lead:
            summary = unlabel(lead["update_text"]) or clip(plain_title(title), 200)
        else:
            summary = unlabel(item.outcome) if item else ""
        # "moved" means a status: the case numbers and plans the vote carried,
        # not the addresses and side topics the hearing mentioned
        also = [TopicRef(c["name"], f"{site}/topics/{c['slug']}", c["to_status"], c["entity_type"])
                for c in topics[1:] if c["to_status"] and c["entity_type"] != "location"]
        for c in topics:
            shown_slugs.add(c["slug"])
        decisions.append(Decision(
            date=as_date(m.meeting_date), body=m.body, headline=headline,
            url=(f"{site}/topics/{lead['slug']}" if lead else f"{site}/meetings/{m.id}"),
            result=vote.motion_result or "voted", tally=tally, split=noes > 0,
            dissent=[name for name, cast in (vote.vote_breakdown or {}).items() if cast == "no"],
            motions=len(rows), summary=clip(summary, 260), watch=watch_url(m, item), also=also,
            tracked=lead is not None))
    # contested and failed first: they're the news; then what moved a tracked
    # topic, ahead of bare agenda titles (appointments, proclamations)
    decisions.sort(key=lambda d: (not (d.split or d.result == "failed"), not d.tracked,
                                  -d.date.toordinal()))

    # decisive moves that weren't a vote of their own
    changes = []
    for c in moved:
        if c["slug"] in shown_slugs or c["kind"] != "status_change" or c["to_status"] not in DECISIVE:
            continue
        shown_slugs.add(c["slug"])
        changes.append(TopicRef(c["name"], f"{site}/topics/{c['slug']}", c["to_status"],
                                c["entity_type"], clip(unlabel(c["update_text"]), 200)))

    # everything else the record touched: names only. Not the addresses and
    # side topics of an item already under Decided, and not bare locations
    # (street names, "Work Session Room 111"): those read as noise in a list.
    discussed: list[TopicRef] = []
    for upd, m, e in session.execute(
        select(EntityUpdate, Meeting, Entity)
        .join(Meeting, EntityUpdate.meeting_id == Meeting.id)
        .join(Entity, EntityUpdate.entity_id == Entity.id)
        .where(Meeting.meeting_date >= since, Entity.entity_type.notin_(("person", "location")))
        .order_by(Meeting.meeting_date.desc(), EntityUpdate.id)
    ):
        if (e.canonical_slug in shown_slugs or is_procedural_topic(e.name)
                or upd.agenda_item_id in decided_items):
            continue
        shown_slugs.add(e.canonical_slug)
        discussed.append(TopicRef(e.name, f"{site}/topics/{e.canonical_slug}",
                                  None, e.entity_type, unlabel(upd.update_text)))

    # projects first, then topics, then case numbers and the like
    discussed.sort(key=lambda t: TOPIC_RANK.get(t.entity_type, 9))

    coming = [
        Coming(u.starts_at, meeting_name(u.title), f"{site}/meetings/upcoming/{u.granicus_event_id}")
        for u in session.scalars(
            select(UpcomingMeeting)
            .where(UpcomingMeeting.starts_at.isnot(None),
                   # starts_at is naive local time; compare in the jurisdiction's zone
                   UpcomingMeeting.starts_at >= now.astimezone(LOCAL_TZ).replace(tzinfo=None),
                   UpcomingMeeting.starts_at <= (now + datetime.timedelta(days=7)).astimezone(LOCAL_TZ).replace(tzinfo=None))
            .order_by(UpcomingMeeting.starts_at))
    ]
    return Briefing(since, now.date(), decisions[:MAX_DECISIONS], changes, discussed, coming[:MAX_COMING])


# -------------------------------------------------------------------- render

def _badge(d: Decision) -> tuple[str, str, str]:
    """(words, background, text colour)."""
    word = {"passed": "Passed", "failed": "Failed"}.get(d.result, d.result.replace("_", " ").capitalize())
    label = f"{word} {d.tally}".strip()
    if d.result == "failed":
        return label, C["tint-rust"], C["tint-rust-text"]
    if d.result == "passed" and d.split:
        return label, C["tint-ochre"], C["tint-ochre-text"]
    if d.result == "passed":
        return label, C["tint-sage"], C["tint-sage-text"]
    return label, C["strong"], C["body"]


def _status_badge(status: str | None) -> tuple[str, str, str]:
    s = (status or "").replace("_", " ")
    if status in ("approved", "completed"):
        return s, C["tint-sage"], C["tint-sage-text"]
    if status in ("denied", "withdrawn"):
        return s, C["tint-rust"], C["tint-rust-text"]
    return s, C["strong"], C["body"]


def _pill(text: str, bg: str, fg: str) -> str:
    return (f'<span style="display:inline-block;padding:2px 9px;border-radius:999px;background:{bg};'
            f'color:{fg};font:600 12px/1.5 {SANS};white-space:nowrap">{esc(text)}</span>')


def _a(url: str, text: str, style: str = "") -> str:
    return (f'<a href="{esc(url)}" style="color:{C["forest"]};text-decoration:underline;'
            f'text-underline-offset:2px;{style}">{esc(text)}</a>')


def _section_head(title: str, aside: str = "") -> str:
    right = f'<td align="right" style="font:13px {SANS};color:{C["muted"]}">{aside}</td>' if aside else ""
    return (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            f'style="margin:28px 0 4px;border-bottom:2px solid {C["ink"]}"><tr>'
            f'<td style="padding-bottom:6px;font:500 21px/1.2 {SERIF};color:{C["ink"]}">{esc(title)}</td>'
            f'{right}</tr></table>')


def _row(inner: str, last: bool = False) -> str:
    border = "" if last else f"border-bottom:1px solid {C['hairline']};"
    return f'<tr><td style="padding:14px 0;{border}">{inner}</td></tr>'


def _rows(rows: list[str]) -> str:
    body = "".join(_row(r, i == len(rows) - 1) for i, r in enumerate(rows))
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{body}</table>'


def _meta(text: str) -> str:
    return f'<div style="margin-top:6px;font:13px/1.5 {SANS};color:{C["muted"]}">{text}</div>'


def _para(text: str) -> str:
    return f'<div style="margin-top:6px;font:15px/1.55 {SANS};color:{C["body"]}">{esc(text)}</div>'


def _briefing_html(b: Briefing) -> str:
    out = []
    if b.decisions:
        rows = []
        for d in b.decisions:
            label, bg, fg = _badge(d)
            where = f"{BODY_LABELS.get(d.body, d.body)} · {day(d.date)}"
            if d.motions > 1:
                where += f" · {d.motions} votes"
            inner = (f'<div style="font:500 18px/1.3 {SERIF};color:{C["ink"]}">'
                     f'{_a(d.url, d.headline, "color:" + C["ink"] + ";text-decoration:none")}</div>'
                     f'<div style="margin-top:6px">{_pill(label, bg, fg)} '
                     f'<span style="font:13px {SANS};color:{C["muted"]}">&nbsp;{esc(where)}</span></div>')
            if d.summary:
                inner += _para(d.summary)
            meta = []
            if d.dissent:
                meta.append("Voted no: " + esc(", ".join(d.dissent)))
            if d.also:
                meta.append("Also moved: " + ", ".join(_a(t.url, t.name) for t in d.also))
            if d.watch:
                meta.append(_a(d.watch, "Watch the vote ▸"))
            if meta:
                inner += _meta(" &nbsp;·&nbsp; ".join(meta))
            rows.append(inner)
        out.append(_section_head("Decided"))
        out.append(_rows(rows))
    if b.changes:
        rows = []
        for t in b.changes:
            label, bg, fg = _status_badge(t.status)
            rows.append(f'<div style="font:600 15px/1.4 {SANS};color:{C["ink"]}">{_a(t.url, t.name, "color:" + C["ink"])}'
                        f' &nbsp;{_pill("now " + label, bg, fg)}</div>' + (_para(t.text) if t.text else ""))
        out.append(_section_head("Status changes"))
        out.append(_rows(rows))
    if b.discussed:
        shown = b.discussed[:MAX_DISCUSSED]
        more = len(b.discussed) - len(shown)
        names = ", ".join(_a(t.url, t.name) for t in shown) + (f", and {more} more" if more else "")
        out.append(_section_head("Also discussed"))
        out.append(f'<p style="margin:12px 0 0;font:15px/1.7 {SANS};color:{C["body"]}">{names}. '
                   f'<span style="color:{C["muted"]}">Discussion only, no vote.</span></p>')
    if b.coming:
        rows = []
        by_day: dict[datetime.date, list[Coming]] = defaultdict(list)
        for c in b.coming:
            by_day[c.when.date()].append(c)
        for d, items in by_day.items():
            lines = "<br>".join(
                f'<span style="color:{C["muted"]}">{esc(clock(c.when))}</span>&nbsp; {_a(c.url, c.name, "color:" + C["ink"])}'
                for c in items)
            rows.append(f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
                        f'<td width="110" valign="top" style="font:600 14px/1.6 {SANS};color:{C["ink"]}">{esc(day(d))}</td>'
                        f'<td style="font:14px/1.6 {SANS};color:{C["body"]}">{lines}</td></tr></table>')
        out.append(_section_head("Coming up"))
        out.append(_rows(rows))
    return "".join(out)


def _lines_html(lines: list[Line]) -> str:
    shown = lines[-MAX_LINES:]  # newest at the bottom, like a timeline
    rows = []
    for ln in shown:
        meta = _a(ln.watch, "Watch ▸") if ln.watch else ""
        rows.append(f'<div style="font:600 13px {SANS};color:{C["muted"]}">{esc(day(ln.date))}</div>'
                    f'{_para(ln.text)}' + (_meta(meta) if meta else ""))
    return _rows(rows)


def _briefing_text(b: Briefing) -> list[str]:
    t = []
    if b.decisions:
        t += ["", "DECIDED", "-------"]
        for d in b.decisions:
            label = _badge(d)[0]
            t.append(f"* {d.headline} — {label} ({BODY_LABELS.get(d.body, d.body)}, {day(d.date)}"
                     + (f", {d.motions} votes" if d.motions > 1 else "") + ")")
            if d.summary:
                t.append(f"  {d.summary}")
            if d.dissent:
                t.append(f"  Voted no: {', '.join(d.dissent)}")
            if d.also:
                t.append(f"  Also moved: {', '.join(x.name for x in d.also)}")
            t.append(f"  {d.url}")
    if b.changes:
        t += ["", "STATUS CHANGES", "--------------"]
        for c in b.changes:
            t.append(f"* {c.name} — now {(c.status or '').replace('_', ' ')}")
            if c.text:
                t.append(f"  {c.text}")
            t.append(f"  {c.url}")
    if b.discussed:
        shown = b.discussed[:MAX_DISCUSSED]
        more = len(b.discussed) - len(shown)
        t += ["", "ALSO DISCUSSED (no vote)", "------------------------",
              ", ".join(x.name for x in shown) + (f", and {more} more" if more else "")]
    if b.coming:
        t += ["", "COMING UP", "---------"]
        for c in b.coming:
            t.append(f"* {day(c.when)}, {clock(c.when)} — {c.name}  {c.url}")
    return t


def subject_for(sections) -> str:
    briefing = next((s for s in sections if s.briefing), None)
    others = [s for s in sections if not s.briefing]
    if briefing:
        b = briefing.briefing
        if b.decisions:
            d = b.decisions[0]
            lead = f"{d.headline} {_badge(d)[0].lower()}"
            more = len(b.decisions) - 1
            subj = f"{_HERE} this week: {clip(lead, 70)}" + (f", plus {more} more decision{'s' if more > 1 else ''}" if more else "")
        else:
            subj = f"{_HERE} this week: what the {_ID.activity_noun} discussed"
        if others:
            subj += f" (and news on {len(others)} thing{'s' if len(others) > 1 else ''} you follow)"
        return subj
    if len(others) == 1:
        return f"CouncilHound: news on {others[0].title}"
    if all(s.sub.kind == "topic" for s in others):
        return f"CouncilHound: news on {len(others)} topics you follow"
    return f"CouncilHound: news on {len(others)} things you follow"


def render(sections, site: str, api: str) -> tuple[str, str, str]:
    """(subject, text, html) for one address."""
    subject = subject_for(sections)
    briefing = next((s for s in sections if s.briefing), None)
    others = [s for s in sections if not s.briefing]

    if briefing:
        b = briefing.briefing
        kicker = f"The Briefing · {short_day(b.since)} – {short_day(b.until)}"
        heading = f"This week at {_SEAT}"
    else:
        kicker, heading = "CouncilHound", "News on what you follow"

    html_parts = [
        f'<div style="font:600 12px/1.4 {SANS};letter-spacing:1.2px;text-transform:uppercase;color:{C["hound"]}">{esc(kicker)}</div>',
        f'<div style="margin-top:6px;font:500 28px/1.15 {SERIF};color:{C["ink"]}">{esc(heading)}</div>',
        f'<div style="margin-top:6px;font:14px/1.5 {SANS};color:{C["muted"]}">{esc(_PLACE)}</div>',
    ]
    text = [kicker.upper(), heading, _PLACE]
    if briefing:
        html_parts.append(_briefing_html(briefing.briefing))
        text += _briefing_text(briefing.briefing)
    for s in others:
        html_parts.append(_section_head(s.title, _a(s.url, "Open page")))
        html_parts.append(_lines_html(s.lines))
        text += ["", s.title.upper(), "-" * len(s.title), s.url]
        for ln in s.lines[-MAX_LINES:]:
            text.append(f"* {day(ln.date)}: {ln.text}" + (f"  Watch: {ln.watch}" if ln.watch else ""))

    unfollows = " &nbsp;·&nbsp; ".join(
        _a(f"{api}/subscriptions/unsubscribe?token={s.sub.token}", f"Unfollow {s.title}") for s in sections)
    # the site footer's chase: rider and hound on the left, the fox ahead on
    # the right. 2x PNGs under /brand/email/; decorative, so empty alt text.
    art = f"{site}/brand/email"
    chase = (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
             f'style="margin-top:36px"><tr>'
             f'<td valign="bottom" align="left"><a href="{site}">'
             f'<img src="{art}/hunting.png" width="150" height="92" alt="" '
             f'style="display:block;border:0;width:150px;height:auto"></a></td>'
             f'<td valign="bottom" align="right">'
             f'<img src="{art}/fox.png" width="48" height="32" alt="" '
             f'style="display:block;border:0;width:48px;height:auto"></td>'
             f'</tr></table>')
    html_parts.append(chase)
    footer = (f'<div style="padding-top:14px;border-top:1px solid {C["hairline"]};'
              f'font:12px/1.6 {SANS};color:{C["muted"]}">'
              f'Summaries are written by AI from public {_ID.short_name} records. Check the linked '
              f'sources before relying on them.<br>{unfollows}<br>'
              f'{_a(site, site.split("://", 1)[-1])}</div>')
    html_parts.append(footer)
    text += ["", "--", f"Summaries are written by AI from public {_ID.short_name} records. "
             "Check the linked sources before relying on them."]
    text += [f"Unfollow {s.title}: {api}/subscriptions/unsubscribe?token={s.sub.token}" for s in sections]

    html = (f'<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head><body style="margin:0;padding:0;background:{C["canvas"]}">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{C["canvas"]}">'
            f'<tr><td align="center" style="padding:28px 16px">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px">'
            f'<tr><td style="text-align:left">{"".join(html_parts)}</td></tr></table>'
            f'</td></tr></table></body></html>')
    return subject, "\n".join(text) + "\n", html
