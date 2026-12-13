"""Nightly topic-digest notifier: watermark advance only on successful send,
one digest per subscriber, and subscription carry-over through merges."""
from councilhound.db.models import Entity, EntityUpdate, Meeting, TopicSubscription
from councilhound import notify
from councilhound.dedupe import merge_entities
from councilhound.entities import resolve_entity

import datetime as _dt
NOW = _dt.datetime(2026, 2, 7, 8, 0, tzinfo=_dt.timezone.utc)  # the fixtures' meetings are Feb 1-5


def _meeting(s, day):
    m = Meeting(granicus_view_id="13", granicus_clip_id=f"n{day}", body="city_council",
                meeting_type="council_meeting", title="City Council Meeting",
                meeting_date=f"2026-02-{day:02d}")
    s.add(m)
    s.flush()
    return m


def _subscribed_entity(s, name, email, confirmed=True):
    e = resolve_entity(s, "project", name)
    sub = TopicSubscription(email=email, entity_id=e.id, token=f"tok-{e.id}-{email}",
                            confirmed=confirmed, last_update_id=0)
    s.add(sub)
    s.flush()
    return e, sub


def test_notify_sends_one_digest_and_advances_watermark(db_session, monkeypatch):
    s = db_session
    m = _meeting(s, 1)
    trail, sub = _subscribed_entity(s, "George Snyder Trail", "a@example.com")
    plaza, sub2 = _subscribed_entity(s, "Courthouse Plaza", "a@example.com")
    u1 = EntityUpdate(entity_id=trail.id, meeting_id=m.id, update_text="cancelled")
    u2 = EntityUpdate(entity_id=plaza.id, meeting_id=m.id, update_text="phase 1 approved")
    s.add_all([u1, u2])
    s.flush()

    outbox = []
    monkeypatch.setattr(notify, "send_email",
                        lambda to, subject, text, html=None: outbox.append((to, subject, text)) or True)

    result = notify.notify_subscribers(s, NOW)
    assert result == {"emails_sent": 1, "subscriptions_caught_up": 2}
    to, subject, text = outbox[0]
    assert to == "a@example.com"
    assert "2 topics" in subject
    assert "cancelled" in text and "phase 1 approved" in text
    assert "unsubscribe?token=" in text
    assert sub.last_update_id == u1.id and sub2.last_update_id == u2.id

    # nothing new -> nothing sent
    outbox.clear()
    assert notify.notify_subscribers(s, NOW)["emails_sent"] == 0


def test_notify_keeps_watermark_on_send_failure_and_skips_unconfirmed(db_session, monkeypatch):
    s = db_session
    m = _meeting(s, 2)
    trail, sub = _subscribed_entity(s, "George Snyder Trail", "a@example.com")
    _, pending = _subscribed_entity(s, "Courthouse Plaza", "b@example.com", confirmed=False)
    s.add(EntityUpdate(entity_id=trail.id, meeting_id=m.id, update_text="news"))
    s.flush()

    monkeypatch.setattr(notify, "send_email", lambda *a, **k: False)
    result = notify.notify_subscribers(s, NOW)
    assert result["emails_sent"] == 0
    assert sub.last_update_id == 0  # unsent news goes out tomorrow instead
    assert pending.last_update_id == 0


def test_merge_carries_subscriptions_to_survivor(db_session):
    s = db_session
    target, t_sub = _subscribed_entity(s, "Davies Property", "a@example.com")
    source, s_sub = _subscribed_entity(s, "Davies Proposal", "b@example.com")
    # a@ follows both: the duplicate row must collapse, not violate unique
    s.add(TopicSubscription(email="a@example.com", entity_id=source.id,
                            token="tok-dup", confirmed=True, last_update_id=0))
    s.flush()

    merge_entities(s, source.canonical_slug, target.canonical_slug)
    s.commit()

    subs = s.query(TopicSubscription).all()
    assert {(x.email, x.entity_id) for x in subs} == {
        ("a@example.com", target.id), ("b@example.com", target.id)}


# --- the broadened follows: member, body, area, weekly briefing -------------
import datetime

from councilhound.db.models import AgendaItem, CityProject, UpcomingMeeting, Vote


def _follow(s, email, **kw):
    sub = TopicSubscription(email=email, token=f"tok-{email}-{kw.get('kind')}-{len(s.new)}",
                            confirmed=True, last_update_id=0, **kw)
    s.add(sub)
    s.flush()
    return sub


class _Outbox(list):
    html: list


def _capture(monkeypatch):
    outbox = _Outbox()
    outbox.html = []

    def send(to, subject, text, html=None):
        outbox.append((to, subject, text))
        outbox.html.append(html)
        return True
    monkeypatch.setattr(notify, "send_email", send)
    return outbox


def test_member_follow_digests_their_votes_only(db_session, monkeypatch):
    s = db_session
    m = _meeting(s, 3)
    mayor = resolve_entity(s, "person", "Catherine Read")
    item = AgendaItem(meeting_id=m.id, label="8", title="Adopt the budget", start_seconds=900)
    s.add(item)
    s.flush()
    s.add(Vote(meeting_id=m.id, agenda_item_id=item.id, description="Adopt",
               motion_result="passed", vote_breakdown={"Read": "yes", "Bates": "no"}))
    s.add(Vote(meeting_id=m.id, description="Adjourn", motion_result="passed",
               vote_breakdown={"Bates": "yes"}))  # the mayor didn't vote: not news
    s.flush()
    sub = _follow(s, "a@example.com", kind="member", entity_id=mayor.id)
    outbox = _capture(monkeypatch)

    assert notify.notify_subscribers(s, NOW)["emails_sent"] == 1
    to, subject, text = outbox[0]
    assert subject == "CouncilHound: news on Catherine Read"
    assert "Voted YES on Adopt the budget (motion passed)" in text
    assert "Adjourn" not in text
    assert "entrytime=900" in text and "/members/catherine-read" in text
    assert sub.last_vote_id == s.query(Vote).order_by(Vote.id.desc()).first().id
    outbox.clear()
    assert notify.notify_subscribers(s, NOW)["emails_sent"] == 0


def test_body_and_area_follows(db_session, monkeypatch):
    s = db_session
    council = _meeting(s, 4)
    pc = Meeting(granicus_view_id="13", granicus_clip_id="pc4", body="planning_commission",
                 meeting_type="planning_commission", title="Planning Commission",
                 meeting_date="2026-02-05")
    s.add(pc)
    s.flush()
    trail = resolve_entity(s, "project", "George Snyder Trail")
    homes = resolve_entity(s, "project", "Willard Way Townhomes")
    s.add(CityProject(external_slug="willard", entity_id=homes.id, name="Willard Way Townhomes",
                      detail_url="https://example.gov", lat=38.8462, lng=-77.3064))
    s.add_all([
        EntityUpdate(entity_id=trail.id, meeting_id=council.id, update_text="trail news"),
        EntityUpdate(entity_id=homes.id, meeting_id=pc.id, update_text="homes recommended"),
    ])
    s.flush()
    body_sub = _follow(s, "b@example.com", kind="body", body="planning_commission")
    near_sub = _follow(s, "n@example.com", kind="area", lat=38.8465, lng=-77.3060,
                       radius_m=400, label="near Old Town")
    far_sub = _follow(s, "f@example.com", kind="area", lat=38.9, lng=-77.4, radius_m=400,
                      label="far away")
    outbox = _capture(monkeypatch)

    result = notify.notify_subscribers(s, NOW)
    assert result["emails_sent"] == 2
    by_to = {to: text for to, _subject, text in outbox}
    assert "homes recommended" in by_to["b@example.com"]
    assert "trail news" not in by_to["b@example.com"]  # council, not commission
    assert "Willard Way Townhomes: homes recommended" in by_to["n@example.com"]
    assert "near Old Town" in by_to["n@example.com"]
    assert "f@example.com" not in by_to
    # every watermark advanced — the far follow too, so it doesn't rescan
    high = s.query(EntityUpdate).order_by(EntityUpdate.id.desc()).first().id
    assert body_sub.last_update_id == near_sub.last_update_id == far_sub.last_update_id == high


def test_weekly_briefing_cadence(db_session, monkeypatch):
    s = db_session
    now = datetime.datetime(2026, 2, 13, 22, 30, tzinfo=datetime.timezone.utc)  # Fri 5:30 pm ET
    m = _meeting(s, 8)
    trail = resolve_entity(s, "project", "George Snyder Trail")
    item = AgendaItem(meeting_id=m.id, label="5", title="Trail phase 2", start_seconds=100)
    s.add(item)
    s.flush()
    s.add(Vote(meeting_id=m.id, agenda_item_id=item.id, motion_result="passed",
               vote_breakdown={"Read": "yes", "Bates": "yes", "Lim": "no"}))
    s.add(EntityUpdate(entity_id=trail.id, meeting_id=m.id, agenda_item_id=item.id,
                       update_text="Phase 2 funded.", status_after="approved"))
    s.add(UpcomingMeeting(granicus_event_id="ev-9", granicus_view_id="13",
                          title="City Council Meeting", body="city_council",
                          starts_at=datetime.datetime(2026, 2, 17, 19, 0)))
    s.flush()
    sub = _follow(s, "w@example.com", kind="briefing")
    outbox = _capture(monkeypatch)

    assert notify.notify_subscribers(s, now=now)["emails_sent"] == 1
    to, subject, text = outbox[0]
    # one decision, led by the topic it moved, with the dissent named
    assert subject == "Fairfax this week: George Snyder Trail passed 2–1"
    assert "* George Snyder Trail — Passed 2–1 (City Council" in text
    assert "Phase 2 funded." in text
    assert "Voted no: Lim" in text
    assert "COMING UP" in text and "City Council  https://councilhound.net/meetings/upcoming/ev-9" in text
    assert sub.last_sent_at == now

    # not again tomorrow, even with the same news in the window
    outbox.clear()
    assert notify.notify_subscribers(s, now=now + datetime.timedelta(days=1))["emails_sent"] == 0
    # a week later with a quiet record: nothing goes out, cadence carries over
    later = now + datetime.timedelta(days=7)
    s.query(Vote).delete()
    s.query(EntityUpdate).delete()
    s.flush()
    assert notify.notify_subscribers(s, now=later)["emails_sent"] == 0
    assert sub.last_sent_at == now


def test_mail_allowlist(monkeypatch):
    from councilhound import mail
    monkeypatch.delenv("MAIL_ALLOWLIST", raising=False)
    assert mail.mail_allowed("anyone@example.com")
    monkeypatch.setenv("MAIL_ALLOWLIST", " Tester@Example.com , other@example.com")
    assert mail.mail_allowed("tester@example.com")
    assert mail.mail_allowed("OTHER@example.com")
    assert not mail.mail_allowed("resident@example.com")
    # held back before any SMTP connection is attempted
    monkeypatch.setattr(mail, "SMTP_HOST", "smtp.invalid")
    monkeypatch.setattr(mail.smtplib, "SMTP", lambda *a, **k: (_ for _ in ()).throw(AssertionError("connected")))
    assert mail.send_email("resident@example.com", "s", "t") is False


def test_replay_digest_for_one_address_only(db_session, monkeypatch):
    s = db_session
    m = _meeting(s, 3)
    trail, mine = _subscribed_entity(s, "George Snyder Trail", "me@example.com")
    _, theirs = _subscribed_entity(s, "Courthouse Plaza", "them@example.com")
    u = EntityUpdate(entity_id=trail.id, meeting_id=m.id, update_text="old news")
    s.add_all([u, EntityUpdate(entity_id=theirs.entity_id, meeting_id=m.id, update_text="x")])
    s.flush()
    # both already caught up past the update, as a fresh follow would be
    mine.last_update_id = theirs.last_update_id = 10_000
    s.flush()

    import datetime
    now = datetime.datetime(2026, 2, 10, tzinfo=datetime.timezone.utc)
    outbox = []
    monkeypatch.setattr(notify, "send_email",
                        lambda to, subject, text, html=None: outbox.append((to, text)) or True)

    # without replay a caught-up follow has nothing to send
    assert notify.notify_subscribers(s, now, only="me@example.com")["emails_sent"] == 0

    # dry run prints and changes nothing
    r = notify.notify_subscribers(s, now, only="ME@example.com", replay_days=14, dry_run=True)
    assert r["would_send"] == 1 and outbox == []
    assert mine.last_update_id == 10_000

    r = notify.notify_subscribers(s, now, only="me@example.com", replay_days=14)
    assert r["emails_sent"] == 1
    assert [to for to, _ in outbox] == ["me@example.com"]
    assert "old news" in outbox[0][1]
    assert theirs.last_update_id == 10_000  # someone else's follow is untouched


def test_replay_restores_watermarks_when_send_fails(db_session, monkeypatch):
    import datetime
    s = db_session
    m = _meeting(s, 4)
    trail, mine = _subscribed_entity(s, "George Snyder Trail", "me@example.com")
    s.add(EntityUpdate(entity_id=trail.id, meeting_id=m.id, update_text="news"))
    mine.last_update_id = 10_000
    s.flush()
    monkeypatch.setattr(notify, "send_email", lambda *a, **k: False)
    now = datetime.datetime(2026, 2, 10, tzinfo=datetime.timezone.utc)
    notify.notify_subscribers(s, now, only="me@example.com", replay_days=14)
    assert mine.last_update_id == 10_000


def test_briefing_reads_as_decisions_not_a_wall(db_session, monkeypatch):
    """The Dec 1 2026 shape: three motions under one agenda item, a closed-
    meeting vote, and work-session discussions the extractor gave a status."""
    s = db_session
    now = datetime.datetime(2026, 2, 13, 22, 30, tzinfo=datetime.timezone.utc)  # Fri 5:30 pm ET
    m = _meeting(s, 9)
    plaza = resolve_entity(s, "project", "Courthouse Plaza")
    rezoning = resolve_entity(s, "case_number", "Z-26-00137")
    school = resolve_entity(s, "project", "Providence Elementary School Renovation")
    school.current_status = "approved"
    street = resolve_entity(s, "location", "10300 Willard Way")
    room = resolve_entity(s, "location", "Work Session Room 111")
    relief = resolve_entity(s, "topic", "Plaza traffic study")
    item = AgendaItem(meeting_id=m.id, label="9", start_seconds=900,
                      title="Public hearing and Council action on a request from Combined Courthouse, LLC")
    closed = AgendaItem(meeting_id=m.id, label="2", title="Action out of closed meeting")
    s.add_all([item, closed])
    s.flush()
    split = {"Read": "yes", "Bates": "yes", "Hall": "yes", "Amos": "yes",
             "Lim": "no", "Cho": "no", "Ruiz": "no"}
    for desc in ("rezoning", "special exception", "certificate"):
        s.add(Vote(meeting_id=m.id, agenda_item_id=item.id, description=desc,
                   motion_result="passed", vote_breakdown=split))
    s.add(Vote(meeting_id=m.id, agenda_item_id=closed.id, motion_result="passed",
               vote_breakdown={"Read": "yes"}))
    s.add_all([
        EntityUpdate(entity_id=plaza.id, meeting_id=m.id, agenda_item_id=item.id,
                     update_text="[9] Council approved 4-3 the redevelopment.", status_after="approved"),
        EntityUpdate(entity_id=rezoning.id, meeting_id=m.id, agenda_item_id=item.id,
                     update_text="[9] Rezoning approved 4-3.", status_after="approved"),
        EntityUpdate(entity_id=school.id, meeting_id=m.id,
                     update_text="[11b] Council discussed the contract during the work session; "
                                 "no action was taken.", status_after="in_progress"),
        # an item's side topics and addresses belong to its decision, not the list
        EntityUpdate(entity_id=street.id, meeting_id=m.id, agenda_item_id=item.id,
                     update_text="[9] Site of the redevelopment."),
        EntityUpdate(entity_id=relief.id, meeting_id=m.id, agenda_item_id=item.id,
                     update_text="[9] Traffic study cited in the hearing."),
        EntityUpdate(entity_id=room.id, meeting_id=m.id, update_text="Work session held here."),
    ])
    s.flush()
    _follow(s, "w@example.com", kind="briefing")
    outbox = _capture(monkeypatch)

    assert notify.notify_subscribers(s, now=now)["emails_sent"] == 1
    _, subject, text = outbox[0]
    assert subject == "Fairfax this week: Courthouse Plaza passed 4–3"
    assert text.count("Courthouse Plaza — Passed 4–3") == 1  # three motions, one entry
    assert "3 votes" in text and "Voted no: Lim, Cho, Ruiz" in text
    assert "Also moved: Z-26-00137" in text
    assert "closed meeting" not in text.lower()
    assert "[9]" not in text and "[11b]" not in text
    # discussion is listed by name, never as a status change
    assert "STATUS CHANGES" not in text
    assert "ALSO DISCUSSED (no vote)" in text and "Providence Elementary School Renovation" in text
    # the site footer's chase scene, from the public site, at its display size
    html = outbox.html[0]
    assert 'src="https://councilhound.net/brand/email/hunting.png" width="150"' in html
    assert 'src="https://councilhound.net/brand/email/fox.png" width="48"' in html
    for noise in ("10300 Willard Way", "Work Session Room 111", "Plaza traffic study"):
        assert noise not in text, noise


def test_follow_digest_skips_news_older_than_a_week(db_session, monkeypatch):
    """A follow carries only the past week: an old watermark (an unconfirmed
    sign-up from months ago) must not unload months of back-history."""
    s = db_session
    old, recent = _meeting(s, 1), _meeting(s, 20)
    trail, sub = _subscribed_entity(s, "George Snyder Trail", "a@example.com")
    _, quiet = _subscribed_entity(s, "Courthouse Plaza", "a@example.com")
    s.add_all([EntityUpdate(entity_id=trail.id, meeting_id=old.id, update_text="months-old news"),
               EntityUpdate(entity_id=trail.id, meeting_id=recent.id, update_text="this week's news"),
               EntityUpdate(entity_id=quiet.entity_id, meeting_id=old.id, update_text="stale")])
    s.flush()
    outbox = _capture(monkeypatch)
    now = datetime.datetime(2026, 2, 24, tzinfo=datetime.timezone.utc)

    assert notify.notify_subscribers(s, now)["emails_sent"] == 1
    (to, subject, text), = outbox
    assert "this week's news" in text and "months-old news" not in text
    assert "Courthouse Plaza" not in text
    # the follow with only old news is caught up quietly, so it isn't rescanned
    high = s.query(EntityUpdate).order_by(EntityUpdate.id.desc()).first().id
    assert sub.last_update_id < high and quiet.last_update_id == high
    outbox.clear()
    assert notify.notify_subscribers(s, now)["emails_sent"] == 0


def test_briefing_goes_out_friday_at_five_city_time(db_session, monkeypatch):
    s = db_session
    et = notify.CITY_TZ
    m = _meeting(s, 10)  # Tue Feb 10
    item = AgendaItem(meeting_id=m.id, label="5", title="Adopt the budget", start_seconds=100)
    s.add(item)
    s.flush()
    s.add(Vote(meeting_id=m.id, agenda_item_id=item.id, motion_result="passed",
               vote_breakdown={"Read": "yes", "Bates": "yes"}))
    s.flush()
    sub = _follow(s, "w@example.com", kind="briefing")
    outbox = _capture(monkeypatch)
    at = lambda d, h, mi=0: datetime.datetime(2026, 2, d, h, mi, tzinfo=et)

    assert notify.briefing_due(at(13, 17)) == at(13, 17)
    assert notify.briefing_due(at(13, 16, 59)) == at(6, 17)
    assert notify.briefing_due(at(16, 9)) == at(13, 17)  # Monday -> last Friday

    # Thursday and Friday afternoon: not yet
    assert notify.notify_subscribers(s, at(12, 20))["emails_sent"] == 0
    assert notify.notify_subscribers(s, at(13, 16, 59))["emails_sent"] == 0
    # the briefing-only pass (hourly catchup) sends it once 5 pm passes
    assert notify.notify_subscribers(s, at(13, 17, 20), kinds={"briefing"})["emails_sent"] == 1
    assert notify.notify_subscribers(s, at(13, 18, 20))["emails_sent"] == 0  # once a week
    # a brand-new follow confirmed Saturday waits for next Friday, not a stale one
    sub2 = _follow(s, "new@example.com", kind="briefing")
    assert notify.notify_subscribers(s, at(14, 18))["emails_sent"] == 0
    assert sub2.last_sent_at is None
    # a test digest (replay) ignores the schedule
    assert notify.notify_subscribers(s, at(14, 18), only="new@example.com",
                                     replay_days=7, dry_run=True)["would_send"] == 1


def test_briefing_only_pass_leaves_other_follows_alone(db_session, monkeypatch):
    s = db_session
    m = _meeting(s, 5)
    trail, sub = _subscribed_entity(s, "George Snyder Trail", "a@example.com")
    s.add(EntityUpdate(entity_id=trail.id, meeting_id=m.id, update_text="news"))
    s.flush()
    outbox = _capture(monkeypatch)
    assert notify.notify_subscribers(s, NOW, kinds={"briefing"})["emails_sent"] == 0
    assert sub.last_update_id == 0
