"""Official records from a jurisdiction's own pages: the Board's summaries
(index page, then each meeting's page) and the Planning Commission's
yearly minutes pages (drafts, then approved scans)."""
import datetime as dt
from pathlib import Path

import pytest
import yaml

from councilhound import minutes_index as mi
from councilhound.db.models import Document, Meeting
from councilhound.jurisdiction import BodyConfig, MinutesIndex

COUNTY = Path(__file__).resolve().parents[1] / "jurisdictions" / "fairfax_county_va.yaml"
TODAY = dt.date(2026, 12, 12)


def _county_body(key: str) -> BodyConfig:
    data = yaml.safe_load(COUNTY.read_text())
    return BodyConfig(**next(b for b in data["bodies"] if b["key"] == key))


class FakeSite:
    def __init__(self, pages: dict[str, str]):
        self.pages = pages
        self.fetched: list[str] = []

    def get(self, url):
        if url.endswith(".pdf"):  # any record is there to read
            class P:
                content = url.encode()
            return P()
        self.fetched.append(url)
        if url not in self.pages:
            raise RuntimeError(f"404 {url}")

        class R:
            text = self.pages[url]
            content = url.encode()
        return R()


def read(content: bytes):
    return f"text of {content.decode()}", ("ocr" if b"Minutes0" in content else "text")


def _meeting(s, body, day, mtype, clip):
    m = Meeting(body=body, meeting_type=mtype, meeting_date=day, title="m",
                granicus_clip_id=clip, granicus_view_id="10", status="extracted")
    s.add(m)
    s.flush()
    return m


PC_2026 = "https://www.fairfaxcounty.gov/planningcommission/meeting-minutes-2026"
PC_FILES = "https://www.fairfaxcounty.gov/planningcommission/sites/planningcommission/files/Assets/Documents/PDF/2026%20minutes/"


def test_pc_minutes_link_names():
    body = _county_body("planning_commission")
    html = "".join(f'<a href="{PC_FILES}{n}">x</a>' for n in [
        "Draft%20Minutes%2001.07.26-MJ.pdf", "Draft%20Minutes%20-%2001.14.26%20-%20CD.pdf",
        "DRAFT%20-%20Minutes%20-%2004.22.26%20-%20CD.pdf", "Draft%20Minutes%204.8.26-MJ.pdf",
        "Minutes062426.pdf", "Draft%20Minutes%207.16.26%20SL.pdf", "Minutes09102025.pdf",
        "01-08-25%20Minutes%20Signed.pdf", "Signed%20Minutes%202-5-25.pdf", "agenda.pdf"])
    got = mi.links(html, PC_2026, body.minutes_index[0].links)
    assert sorted(got) == [dt.date(2025, 1, 8), dt.date(2025, 2, 5), dt.date(2025, 9, 10),
                           dt.date(2026, 1, 7), dt.date(2026, 1, 14), dt.date(2026, 4, 8),
                           dt.date(2026, 4, 22), dt.date(2026, 6, 24), dt.date(2026, 7, 16)]


def test_draft_names():
    assert mi.is_draft("x/Draft%20Minutes%204.8.26-MJ.pdf")
    assert mi.is_draft("x/DRAFT%20-%20Minutes%20-%2004.22.26%20-%20CD.pdf")
    assert not mi.is_draft("x/Draft%20Minutes%2012.3.25-MJ%20-%20FINAL%20SIGNED.pdf")
    assert not mi.is_draft("x/Minutes062426.pdf")


def test_board_summary_link_names():
    body = _county_body("board_of_supervisors")
    base = "https://www.fairfaxcounty.gov/boardofsupervisors/sites/boardofsupervisors/files/Assets/"
    html = "".join(f'<a href="{base}{n}">x</a>' for n in [
        "meeting-materials/2026/07-14-26%20Final%20Summary.pdf", "NEW-09-15-26%20Final%20Summary.pdf",
        "meeting-materials/2026/04-28-26_FINAL-Summary_(Accessibility-Done).pdf",
        "documents/04-07-26-Final-City-and-County-Interjurisdictional-Committee-Meeting-Final-Summary.pdf",
        "December%208%20Board%20Matters.pdf"])
    got = mi.links(html, "https://www.fairfaxcounty.gov/boardofsupervisors/x", body.minutes_index[0].links)
    assert sorted(got) == [dt.date(2026, 4, 28), dt.date(2026, 7, 14), dt.date(2026, 9, 15)]


def test_pc_draft_then_approved_minutes(db_session):
    body = _county_body("planning_commission")
    index = body.minutes_index[0]
    s = db_session
    regular = _meeting(s, "planning_commission", dt.date(2026, 4, 8), "planning_commission", "1")
    _meeting(s, "planning_commission", dt.date(2026, 4, 8), "planning_commission_committee", "2")
    june = _meeting(s, "planning_commission", dt.date(2026, 6, 24), "planning_commission", "3")
    s.commit()
    draft = f"{PC_FILES}Draft%20Minutes%204.8.26-MJ.pdf"
    site = FakeSite({PC_2026: f'<a href="{draft}">d</a><a href="{PC_FILES}Minutes062426.pdf">f</a>'})
    got = mi.sync_index(s, body, index, get=site.get, read=read, today=TODAY)
    assert got == {"added": 2, "replaced": 0, "ocr": 1}
    # the regular meeting gets the record, not the committee meeting that day
    doc = s.query(Document).filter_by(meeting_id=regular.id).one()
    assert doc.title == "Planning Commission draft minutes, April 8, 2026"
    assert s.query(Document).filter_by(meeting_id=june.id).one().title == \
        "Planning Commission minutes, June 24, 2026"
    # the 2025 page was read too; next year's page missing is no error
    assert "https://www.fairfaxcounty.gov/planningcommission/meeting-minutes-2025" in site.fetched

    # nothing new: nothing read again
    assert mi.sync_index(s, body, index, get=site.get, read=read, today=TODAY)["added"] == 0

    # the approved copy replaces the draft in place (one minutes doc)
    final = f"{PC_FILES}Minutes040826.pdf"
    site.pages[PC_2026] = f'<a href="{final}">a</a><a href="{PC_FILES}Minutes062426.pdf">f</a>'
    first_fetch = doc.fetched_at
    got = mi.sync_index(s, body, index, get=site.get, read=read, today=TODAY)
    assert got["replaced"] == 1 and got["added"] == 0
    doc = s.query(Document).filter_by(meeting_id=regular.id).one()
    assert doc.source_url == final and doc.title == "Planning Commission minutes, April 8, 2026"
    assert doc.fetched_at > first_fetch

    # a draft listed again never displaces the approved copy
    site.pages[PC_2026] = f'<a href="{draft}">d</a>'
    assert mi.sync_index(s, body, index, get=site.get, read=read, today=TODAY)["replaced"] == 0


def test_board_summary_from_the_meeting_page(db_session):
    body = _county_body("board_of_supervisors")
    index = body.minutes_index[0]
    s = db_session
    sep = _meeting(s, "board_of_supervisors", dt.date(2026, 9, 15), "bos_meeting", "11")
    jul = _meeting(s, "board_of_supervisors", dt.date(2026, 7, 14), "bos_meeting", "12")
    dec = _meeting(s, "board_of_supervisors", dt.date(2026, 12, 8), "bos_meeting", "13")
    _meeting(s, "board_of_supervisors", dt.date(2027, 1, 12), "bos_meeting", "14")
    s.commit()
    files = "https://www.fairfaxcounty.gov/boardofsupervisors/sites/boardofsupervisors/files/Assets/"
    jul_url = f"{files}meeting-materials/2026/07-14-26%20Final%20Summary.pdf"
    site = FakeSite({
        index.url: f'<a href="{jul_url}">s</a>',
        "https://www.fairfaxcounty.gov/boardofsupervisors/sep-15-2026-meeting":
            f'<a href="{files}NEW-09-15-26%20Final%20Summary.pdf">Board Summary</a>'
            f'<a href="{jul_url}">older</a>',
        "https://www.fairfaxcounty.gov/boardofsupervisors/dec-08-2026-meeting":
            f'<a href="{files}December%208%20Board%20Matters.pdf">Draft Board Matters</a>',
    })
    got = mi.sync_index(s, body, index, get=site.get, read=read, today=TODAY)
    assert got["added"] == 2
    assert s.query(Document).filter_by(meeting_id=sep.id).one().source_url.endswith(
        "NEW-09-15-26%20Final%20Summary.pdf")
    assert s.query(Document).filter_by(meeting_id=jul.id).one().title == \
        "Board of Supervisors meeting summary, July 14, 2026"
    assert s.query(Document).filter_by(meeting_id=dec.id).count() == 0
    # the index covered July; a future meeting has no page to read yet
    assert not any("jul-14" in u or "jan-12-2027" in u for u in site.fetched)

    # meetings with a final record are not looked up again
    site.fetched.clear()
    mi.sync_index(s, body, index, get=site.get, read=read, today=TODAY)
    assert site.fetched == [index.url, "https://www.fairfaxcounty.gov/boardofsupervisors/dec-08-2026-meeting"]


def test_a_scan_is_read_by_ocr(monkeypatch):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    doc.new_page()
    blank = doc.tobytes()
    monkeypatch.setattr(mi, "ocr_pages", lambda d: "CARRIED BY A VOTE OF 10-0")
    assert mi.pdf_text(blank) == ("CARRIED BY A VOTE OF 10-0", "ocr")

    typed = fitz.open()
    typed.new_page().insert_text((72, 72), "\n".join(["The motion carried by a vote of 12-0."] * 8))
    text, how = mi.pdf_text(typed.tobytes())
    assert how == "text" and "12-0" in text


def test_single_index_mapping_still_reads():
    b = BodyConfig(key="x", label="X", short="x",
                   minutes_index={"url": "https://e/x", "link": "(?P<y>\\d{4})-(?P<m>\\d\\d)-(?P<d>\\d\\d)"})
    assert isinstance(b.minutes_index[0], MinutesIndex) and b.minutes_index[0].links
