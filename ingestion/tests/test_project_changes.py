from datetime import date

from sqlalchemy import select

from councilhound.db.models import CityProject, ProjectChange, ProjectPageSnapshot
from councilhound.project_changes import (
    crawl,
    diff_sections,
    find_dates,
    og_image,
    page_sections,
    record_page,
    sentences,
)

TODAY = date(2026, 12, 10)

PAGE_V1 = """
<html><head>
<meta property="og:image" content="https://www.fairfaxva.gov/files/projects/blenheim.jpg?w=1200" />
</head><body><main>
<h2>Construction Alert: Utility Work and Detour</h2>
<p>Dec. 14, 2026 – Feb. 12, 2027</p>
<p>Starting Dec. 14, construction crews will begin installing an underground utility duct
bank along Blenheim Boulevard from Lion Run to Ridge Avenue. Work hours are 7 a.m. to 4 p.m.
Monday–Saturday.</p>
<h2>Project Status</h2>
<p>City Council awarded a construction contract in the amount of $21,770,570.</p>
<h2>Renderings</h2>
<p><a href="/a.pdf">Rendering: Typical Section (PDF, 296KB)</a></p>
<h2>Frequently Asked Questions (FAQ)</h2>
<p>Q: What is being built? A: Sidewalks.</p>
<h2>Contact details</h2>
<p>(703) 385-7810</p>
</main></body></html>
"""

PAGE_V2 = PAGE_V1.replace(
    "<p>City Council awarded a construction contract in the amount of $21,770,570.</p>",
    "<p>City Council awarded a construction contract in the amount of $21,770,570. "
    "Phase 2 begins March 2, 2027 on the north side.</p>",
).replace(
    "Rendering: Typical Section (PDF, 296KB)</a></p>",
    "Rendering: Typical Section (PDF, 300KB)</a> <a href='/b.pdf'>Rendering: Old Post Road (PDF, 1MB)</a></p>",
).replace("A: Sidewalks.", "A: Sidewalks and a cycle track.")


def test_sections_skip_chrome_and_file_sizes():
    sections = page_sections(PAGE_V1)
    assert "Contact details" not in sections
    assert sentences(sections["Renderings"]) == ["Rendering: Typical Section"]
    assert og_image(PAGE_V1).endswith("blenheim.jpg?w=1200")


def test_sentences_keep_abbreviations_together():
    text = "Starting Dec. 14, crews will dig. Work hours are 7 a.m. to 4 p.m. Monday. Done."
    assert sentences(text) == [
        "Starting Dec. 14, crews will dig.",
        "Work hours are 7 a.m. to 4 p.m. Monday.",
        "Done.",
    ]


def test_dates_without_a_year_take_the_nearest_one():
    assert find_dates("Starting Dec. 14, crews", TODAY) == [date(2026, 12, 14)]
    assert find_dates("through Feb. 12", TODAY) == [date(2027, 2, 12)]
    assert find_dates("On October 27, 2026, a briefing", TODAY) == [date(2026, 10, 27)]


def test_diff_reports_added_sentences_and_new_documents_only():
    old = page_sections(PAGE_V1)
    new = page_sections(PAGE_V2)
    changes = {c["section"]: c for c in diff_sections(old, new, TODAY)}
    # FAQ rewrites are not news; a file-size change alone is not news
    assert set(changes) == {"Project Status", "Renderings"}
    status = changes["Project Status"]
    assert status["summary"] == "Phase 2 begins March 2, 2027 on the north side."
    assert status["event_date"] == date(2027, 3, 2) or status["event_date"] is None
    assert changes["Renderings"]["summary"] == "New on the page: Rendering: Old Post Road"


def test_record_page_baseline_then_diff(db_session):
    project = CityProject(external_slug="Blenheim", name="Blenheim Blvd Multimodal Improvements",
                          detail_url="https://example/Blenheim", project_type="City Project")
    db_session.add(project)
    db_session.commit()

    first = record_page(db_session, project, PAGE_V1, today=TODAY)
    db_session.commit()
    assert first == {"changes": 1, "baseline": True}
    assert project.image_url.endswith("blenheim.jpg?w=1200")
    dated = db_session.scalars(select(ProjectChange)).one()
    assert dated.kind == "dated"
    assert dated.event_date == date(2026, 12, 14)
    assert dated.summary.startswith("Starting Dec. 14, construction crews")

    # the same page again: nothing new
    assert record_page(db_session, project, PAGE_V1, today=TODAY)["changes"] == 0

    second = record_page(db_session, project, PAGE_V2, today=TODAY)
    db_session.commit()
    assert second == {"changes": 2, "baseline": False}
    snap = db_session.scalars(select(ProjectPageSnapshot)).one()
    assert "Phase 2" in snap.sections["Project Status"]

    # a crawl over the stored project reads the page through the injected fetch
    totals = crawl(db_session, fetch=lambda url: PAGE_V2, today=TODAY)
    assert totals == {"pages": 1, "baselines": 0, "changes": 0, "errors": []}


def test_yearless_dates_inherit_the_sentence_year():
    assert find_dates("On June 12, 2018 Council continued it to September 11.", TODAY) == [
        date(2018, 6, 12), date(2018, 9, 11)]


def test_dated_sentences_lead_with_the_newest():
    from councilhound.project_changes import dated_sentences

    sections = {"Project Updates": "On Oct. 12, 2026, the Planning Commission held a briefing. "
                                   "On Dec. 8, 2026, the City Council denied the rezoning."}
    (change,) = dated_sentences(sections, TODAY)
    assert change["event_date"] == date(2026, 12, 8)
    assert change["summary"].startswith("On Dec. 8, 2026, the City Council denied")
