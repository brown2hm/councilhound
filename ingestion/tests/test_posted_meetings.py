"""Upcoming meetings from the jurisdiction's own site (posted agendas and a
yearly schedule), ahead of Granicus."""
import datetime as dt

from councilhound import posted_meetings
from councilhound.db.models import UpcomingMeeting

SCHEDULE = """THIS IS A DRAFT SCHEDULE
January 2027
Jan. 12, 2027
9:30 a.m. – Board of Supervisors Meeting (Public Comment)
Jan. 22, 2027
4:00 p.m. – Legislative Committee
February 2027
Feb. 2, 2027
9:30 a.m. – Board of Supervisors Meeting
Feb. 9, 2027
11:00 a.m. – Economic Initiatives Committee
View the Board of Supervisors Meetings Archive
March 2, 2027
1:30 p.m. – Board of Supervisors Meeting
"""


def test_parse_schedule_takes_dates_from_the_line_above():
    got = posted_meetings.parse_schedule(SCHEDULE, "Board of Supervisors Meeting")
    assert got == [dt.datetime(2027, 1, 12, 9, 30), dt.datetime(2027, 2, 2, 9, 30),
                   dt.datetime(2027, 3, 2, 13, 30)]


class _Rule:
    def __init__(self, **kw):
        self.posted_agenda_days = kw.get("days", 0)
        self.schedule_url = kw.get("url")
        self.schedule_title = kw.get("title")


class _Body:
    def __init__(self, key, label, rule, template=None):
        self.key, self.label, self.upcoming, self.agenda_url_template = key, label, rule, template


class _Resp:
    def __init__(self, content=b"", text="", ctype="text/html"):
        self.content, self.text, self.headers = content, text, {"Content-Type": ctype}


def test_sync_adds_posted_and_scheduled_meetings_and_yields_to_granicus(db_session, monkeypatch):
    bos = _Body("board_of_supervisors", "Board of Supervisors",
                _Rule(url="https://x/%Y-board-meetings", title="Board of Supervisors Meeting"))
    pc = _Body("planning_commission", "Planning Commission", _Rule(days=30),
               template="https://x/calendar/%Y/%-m.%-d.%y.pdf")
    monkeypatch.setattr(posted_meetings.JURISDICTION, "bodies", [bos, pc])

    def fake_get(url):
        if url == "https://x/2027-board-meetings":
            return _Resp(text=SCHEDULE.replace("\n", "<br>"))
        if url in ("https://x/calendar/2027/1/6/27.pdf".replace("/1/6/", "/1.6."),):
            return _Resp(content=b"%PDF-")
        return None
    monkeypatch.setattr(posted_meetings, "_get", fake_get)
    monkeypatch.setattr(posted_meetings, "_pdf_text",
                        lambda c: "PLANNING COMMISSION MEETING AGENDA Wednesday, January 6, 2027, at 7:30 PM RZ-2026-MV-00044")
    # Granicus already lists the Jan 12 Board meeting: the posted copy yields
    db_session.add(UpcomingMeeting(granicus_event_id="9", granicus_view_id="7", title="BOS",
                                   body="board_of_supervisors", starts_at=dt.datetime(2027, 1, 12, 9, 30)))
    db_session.commit()

    assert posted_meetings.sync(db_session, today=dt.date(2026, 12, 12)) == {"posted": 2, "removed": 0}
    rows = {(u.body, u.starts_at) for u in db_session.query(UpcomingMeeting)
            .filter_by(granicus_view_id="posted")}
    assert rows == {("planning_commission", dt.datetime(2027, 1, 6, 19, 30)),
                    ("board_of_supervisors", dt.datetime(2027, 2, 2, 9, 30))}
    pc_row = db_session.query(UpcomingMeeting).filter_by(body="planning_commission").one()
    assert "RZ-2026-MV-00044" in pc_row.agenda_text

    # next run, nothing posted any more: the posted rows go, Granicus's stays
    monkeypatch.setattr(posted_meetings, "_get", lambda url: None)
    assert posted_meetings.sync(db_session, today=dt.date(2026, 12, 12)) == {"posted": 0, "removed": 2}
    assert db_session.query(UpcomingMeeting).count() == 1
