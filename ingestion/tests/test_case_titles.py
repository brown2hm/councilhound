"""Plain-English titles over case numbers, and the aerial picture of a case."""
from councilhound import case_titles
from councilhound.db.models import CityProject
from councilhound.scraper.arcgis_projects import _extent, picture_url


def _row(db, slug, description):
    p = CityProject(external_slug=slug, name=slug.upper(), detail_url="https://x",
                    project_type="Special Exception", description=description, applicant="Glorious Child Care LLC")
    db.add(p)
    db.commit()
    return p


def test_titles_are_written_once_and_rewritten_when_the_case_changes(db_session):
    a = _row(db_session, "se-1", "Child Care Center serving up to 30 children")
    _row(db_session, "se-2", None)  # nothing to write from: keeps its case number
    asked = []

    def ask(cases):
        asked.append([c["id"] for c in cases])
        return {c["id"]: "child care center for up to 30 children." for c in cases}

    assert case_titles.write_titles(db_session, ask=ask) == {"pending": 1, "written": 1, "failed": 0}
    assert a.short_title == "Child care center for up to 30 children"
    assert case_titles.write_titles(db_session, ask=ask)["pending"] == 0  # unchanged: not asked again
    a.description = "Child Care Center serving up to 60 children"
    db_session.commit()
    assert case_titles.write_titles(db_session, ask=ask)["written"] == 1
    assert asked == [[a.id], [a.id]]


def test_a_failed_batch_leaves_the_titles_for_next_time(db_session):
    a = _row(db_session, "se-1", "Drive-through ATM")

    def ask(cases):
        raise RuntimeError("overloaded")

    assert case_titles.write_titles(db_session, ask=ask)["failed"] == 1
    assert a.short_title is None and a.short_title_key is None


def test_picture_is_the_case_site_widened_to_four_by_three():
    ext = _extent({"rings": [[[-77.2822, 38.8728], [-77.2813, 38.8728], [-77.2813, 38.8733], [-77.2822, 38.8728]]]})
    assert ext == (-77.2822, 38.8728, -77.2813, 38.8733)
    url = picture_url(ext, {"image_server": "https://img.example/ImageServer", "size": [480, 360]})
    assert url.startswith("https://img.example/ImageServer/exportImage?bbox=")
    assert "bboxSR=4326&size=480,360&format=jpg" in url
    bbox = [float(v) for v in url.split("bbox=")[1].split("&")[0].split(",")]
    width_m = (bbox[2] - bbox[0]) * 111_320 * 0.7782
    height_m = (bbox[3] - bbox[1]) * 111_320
    assert width_m >= 159 and abs(width_m / height_m - 4 / 3) < 0.01
    assert picture_url(None, {"image_server": "x"}) is None
    assert picture_url(ext, {}) is None
