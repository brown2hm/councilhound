"""Hybrid search: exact-phrase keyword hits + pgvector semantic hits, with
watch links and dedupe between the two paths."""
import datetime

from councilhound.db.models import Meeting, TranscriptChunk

from tests.test_endpoints import _seed


def test_keyword_and_semantic_search(client, db, monkeypatch):
    _seed(db)
    # identical vector to the seeded embeddings -> distance 0, passes the cutoff
    monkeypatch.setattr("app.routers.search.embed_query", lambda q: [0.1] * 768)

    data = client.get("/search/", params={"q": "design contract"}).json()
    kinds = {(r["kind"], r["match"]) for r in data["results"]}
    # agenda item title matches by keyword; the transcript chunk matches by
    # keyword too and must NOT be duplicated by the semantic pass
    assert ("agenda_item", "keyword") in kinds
    assert ("transcript", "keyword") in kinds
    transcript_hits = [r for r in data["results"] if r["kind"] == "transcript"]
    assert len(transcript_hits) == 1
    assert transcript_hits[0]["watch_url"].endswith("starttime=120&entrytime=120")

    # a query with no exact match still gets the semantic transcript hit
    data = client.get("/search/", params={"q": "walking path agreement"}).json()
    assert [r["match"] for r in data["results"]] == ["semantic"]

    # body filter excludes the council meeting entirely
    data = client.get("/search/", params={"q": "design contract",
                                          "body": "planning_commission"}).json()
    assert data["results"] == []


def test_keyword_hits_are_merged_newest_first(client, db, monkeypatch):
    _seed(db)
    monkeypatch.setattr("app.routers.search.embed_query", lambda q: [0.1] * 768)
    later = Meeting(granicus_clip_id="900", granicus_view_id="13", body="city_council",
                    meeting_type="council_regular", meeting_date=datetime.date(2026, 12, 1),
                    title="City Council Special Meeting", status="extracted")
    db.add(later)
    db.flush()
    db.add(TranscriptChunk(meeting_id=later.id, start_seconds=60, end_seconds=90,
                           text="I move to award the design contract as presented."))
    db.commit()

    results = client.get("/search/", params={"q": "design contract"}).json()["results"]
    keyword = [r for r in results if r["match"] == "keyword"]
    # what was said last night outranks an agenda item from an older meeting
    assert (keyword[0]["kind"], keyword[0]["date"]) == ("transcript", "2026-12-01")
    assert [r["date"] for r in keyword] == sorted((r["date"] for r in keyword), reverse=True)
    # within one meeting the agenda item still leads the transcript
    same_day = [r["kind"] for r in keyword if r["date"] == "2025-01-07"]
    assert same_day == ["agenda_item", "transcript"]


def test_items_filed_under_a_matching_topic_are_found(client, db, monkeypatch):
    _seed(db)
    monkeypatch.setattr("app.routers.search.embed_query", lambda q: [0.1] * 768)
    # "Trail design contract" never says "Snyder", but it is filed under the trail
    data = client.get("/search/", params={"q": "george snyder"}).json()
    hit = next(r for r in data["results"] if r["kind"] == "agenda_item")
    assert hit["match"] == "topic" and hit["item_label"] == "7a"
    assert hit["topic"] == {"slug": "george-snyder-trail", "name": "George Snyder Trail"}

    # an item whose own text matches is a plain keyword hit, listed once
    data = client.get("/search/", params={"q": "trail"}).json()
    items = [r for r in data["results"] if r["kind"] == "agenda_item" and r["item_label"] == "7a"]
    assert [r["match"] for r in items] == ["keyword"]

    # the body filter applies to topic-filed items too
    data = client.get("/search/", params={"q": "george snyder", "body": "planning_commission"}).json()
    assert [r for r in data["results"] if r["kind"] == "agenda_item"] == []


def test_search_query_validation(client, db):
    _seed(db)
    assert client.get("/search/", params={"q": "a"}).status_code == 422
