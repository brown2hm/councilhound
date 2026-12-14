"""
Command-line entrypoint for the ingestion pipeline.

  python -m councilhound.cli init-db                      # create/upgrade schema (Alembic)
  python -m councilhound.cli discover --since 2024-07-01  # meetings rows only
  python -m councilhound.cli ingest --since 2024-07-01    # discover + documents + audio
  python -m councilhound.cli ingest --limit 3 --skip-media
  python -m councilhound.cli status                       # counts by status/type
"""
import logging
from datetime import datetime

import click

from councilhound.bodies import BODY_KEYS
from councilhound.config import GRANICUS_VIEW_IDS, JURISDICTION_SLUG

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("pgserver").setLevel(logging.WARNING)


def _parse_date(_ctx, _param, value):
    if value is None:
        return None
    return datetime.strptime(value, "%Y-%m-%d").date()


view_id_option = click.option("--view-id", default=GRANICUS_VIEW_IDS[0], show_default=True)
body_option = click.option(
    "--body", "bodies", multiple=True, type=click.Choice(BODY_KEYS),
    help="only these bodies (repeatable); default all tracked bodies")
since_option = click.option("--since", callback=_parse_date, default=None, help="YYYY-MM-DD")
until_option = click.option("--until", callback=_parse_date, default=None, help="YYYY-MM-DD")
limit_option = click.option("--limit", type=int, default=None, help="max meetings to process")


# The nightly `daily`, the hourly `catchup` and ad-hoc one-off machines all
# share one database. Each stage takes a Postgres advisory lock
# (councilhound.db.session.stage_lock) so a runner that finds another one in
# the same stage skips it — exit 0, one log line — instead of paying for the
# same LLM/transcription calls and dying on the unique constraint.
def _skipped(stage, label=None):
    msg = f"another runner holds {stage}; skipping"
    logging.getLogger(__name__).warning(msg)
    click.echo(f"{label:<14}{msg}" if label else msg)


def _run_stage(stage, label, fn):
    """Composite-run helper: echo ``fn()``'s result under the stage lock, or
    the skip line when another runner holds the stage."""
    from councilhound.db.session import stage_lock

    with stage_lock(stage) as held:
        if not held:
            _skipped(stage, label)
            return
        click.echo(f"{label:<14}{fn()}")


@click.group()
def cli():
    pass


@cli.command("project-docs-index")
@click.option("--slug", default=None, help="one project by its City page slug")
@click.option("--refresh", is_flag=True, help="re-read documents already in the index")
def project_docs_index(slug, refresh):
    """Make the documents listed on each development project's City page
    searchable by /ask: download (cached), extract, embed. Run locally
    (fairfaxva.gov blocks cloud IPs) with DATABASE_URL pointed at the
    database to fill. No model calls."""
    from councilhound.db.session import get_session
    from councilhound.project_docs import index_all

    with get_session() as session:
        click.echo(index_all(session, slug=slug, refresh=refresh))


@cli.command("init-db")
def init_db():
    """Create/upgrade the database schema via Alembic."""
    import os
    from alembic import command
    from alembic.config import Config

    ini = os.path.join(os.path.dirname(__file__), "..", "..", "alembic.ini")
    cfg = Config(os.path.abspath(ini))
    command.upgrade(cfg, "head")
    click.echo("schema up to date")


@cli.command()
@view_id_option
@since_option
@until_option
@limit_option
@body_option
def discover(view_id, since, until, limit, bodies):
    """Phase 1: discover in-scope meetings and upsert meetings rows."""
    from councilhound import pipeline
    from councilhound.db.session import get_session

    with get_session() as session:
        result = pipeline.discover(session, view_id, since=since, until=until, limit=limit,
                                   bodies=bodies or None)
    click.echo(result)


@cli.command()
@view_id_option
@since_option
@until_option
@limit_option
@click.option("--skip-media", is_flag=True, help="skip MP3 downloads (documents only)")
@body_option
def ingest(view_id, since, until, limit, skip_media, bodies):
    """Phase 1: discover + fetch documents and audio for in-scope meetings."""
    from councilhound import pipeline
    from councilhound.db.session import get_session, stage_lock

    with stage_lock("ingest") as held:
        if not held:
            _skipped("ingest")
            return
        with get_session() as session:
            run = pipeline.run_ingest(
                session, view_id, since=since, until=until, limit=limit,
                skip_media=skip_media, bodies=bodies or None,
            )
            click.echo(
                f"run {run.id}: {run.meetings_processed} meetings processed, "
                f"{len(run.errors or [])} errors"
            )
            for err in run.errors or []:
                click.echo(f"  clip {err['clip_id']}: {err['error']}")


@cli.command("extract-text")
@limit_option
def extract_text(limit):
    """Phase 2: extract raw_text for downloaded documents (PDF/HTML)."""
    from councilhound.db.session import get_session
    from councilhound.extraction.pdf_text import extract_pending

    with get_session() as session:
        click.echo(extract_pending(session, limit=limit))


@cli.command()
@limit_option
@click.option("--clip-id", default=None, help="transcribe a single meeting by Granicus clip_id")
def transcribe(limit, clip_id):
    """Phase 2: transcribe downloaded meeting audio into transcript_chunks."""
    from sqlalchemy import select

    from councilhound.db.models import Meeting
    from councilhound.db.session import get_session, stage_lock
    from councilhound.extraction.transcript import transcribe_meeting, transcribe_pending

    with stage_lock("transcribe") as held:
        if not held:
            _skipped("transcribe")
            return
        with get_session() as session:
            if clip_id:
                meeting = session.scalar(
                    select(Meeting).where(Meeting.granicus_clip_id == clip_id))
                if not meeting:
                    raise click.ClickException(f"no meeting with clip_id={clip_id}")
                click.echo(f"{transcribe_meeting(session, meeting)} chunks")
            else:
                click.echo(transcribe_pending(session, limit=limit))


@cli.command()
@body_option
@since_option
@until_option
@limit_option
@click.option("--clip-id", default=None, help="one meeting by Granicus clip_id")
@click.option("--min-coverage", type=float, default=0.9, show_default=True,
              help="keep the old transcript if the new one has fewer of its words")
@click.option("--dry-run", is_flag=True, help="transcribe and report, change nothing")
def retranscribe(bodies, since, until, limit, clip_id, min_coverage, dry_run):
    """Re-transcribe already-transcribed meetings with speaker labels, newest
    first. Resumable; local only (needs Granicus audio + pyannote)."""
    import tempfile
    import time

    from councilhound.db.session import get_session, stage_lock
    from councilhound.extraction.retranscribe import LOG_PATH, candidates, retranscribe_meeting

    def hm(seconds: float) -> str:
        return f"{int(seconds // 3600)}h{int(seconds % 3600 // 60):02d}m"

    log = logging.getLogger(__name__)
    with get_session() as session:
        meetings = candidates(session, bodies=bodies, since=since, until=until,
                              clip_id=clip_id, limit=limit)
        audio_left = sum(m.duration_seconds or 0 for m in meetings)
        click.echo(f"{len(meetings)} meeting(s), {hm(audio_left)} of audio, to re-transcribe; "
                   f"log: {LOG_PATH}")
        tally: dict[str, int] = {}
        failures_in_a_row = 0
        started, audio_done = time.monotonic(), 0
        with tempfile.TemporaryDirectory(prefix="retranscribe-") as workdir:
            for n, meeting in enumerate(meetings, 1):
                # per meeting, so the overnight routine can interleave
                with stage_lock("transcribe") as held:
                    if not held:
                        _skipped("transcribe")
                        click.echo("stopping; re-run to resume")
                        break
                    label = f"{meeting.meeting_date} {meeting.body} (clip {meeting.granicus_clip_id})"
                    click.echo(f"[{n}/{len(meetings)}] {label}, {hm(meeting.duration_seconds or 0)} "
                               f"of audio — started {time.strftime('%H:%M')}")
                    try:
                        r = retranscribe_meeting(session, meeting, workdir,
                                                 min_coverage=min_coverage, dry_run=dry_run)
                    except Exception as exc:
                        session.rollback()
                        log.exception("retranscribe failed for meeting %s", meeting.id)
                        click.echo(f"{label}: FAILED {exc}")
                        tally["failed"] = tally.get("failed", 0) + 1
                        failures_in_a_row += 1
                        if failures_in_a_row >= 2:
                            click.echo("two failures in a row; stopping")
                            break
                        continue
                    failures_in_a_row = 0
                    tally[r["status"]] = tally.get(r["status"], 0) + 1
                    click.echo(f"{label}: {r['status']} — {r['old_chunks']}→{r['new_chunks']} chunks, "
                               f"{r['speakers']} speakers, coverage {r['coverage']:.0%}, "
                               f"loops {r['old_loop_chunks']}→{r['new_loop_chunks']}, {r['seconds']}s")
                    # ETA from compute time per hour of audio so far
                    audio_done += meeting.duration_seconds or 0
                    audio_left -= meeting.duration_seconds or 0
                    if audio_done:
                        eta = (time.monotonic() - started) / audio_done * audio_left
                        click.echo(f"    {n}/{len(meetings)} done; {hm(audio_left)} of audio left, "
                                   f"about {hm(eta)} to go (≈{time.strftime('%a %H:%M', time.localtime(time.time() + eta))})")
        click.echo(tally)


@cli.command("name-speakers")
@body_option
@limit_option
@click.option("--clip-id", default=None, help="one meeting by Granicus clip_id (re-runs it)")
def name_speakers(bodies, limit, clip_id):
    """Name each meeting's diarized speakers from cues in the transcript
    (one Claude call per meeting). Only high-confidence names are shown."""
    from sqlalchemy import select

    from councilhound.db.models import Meeting
    from councilhound.db.session import get_session, stage_lock
    from councilhound.extraction.speaker_names import name_meeting, name_pending

    with stage_lock("name_speakers") as held:
        if not held:
            _skipped("name_speakers")
            return
        with get_session() as session:
            if clip_id:
                meeting = session.scalar(select(Meeting).where(Meeting.granicus_clip_id == clip_id))
                if not meeting:
                    raise click.ClickException(f"no meeting with clip_id={clip_id}")
                click.echo(name_meeting(session, meeting))
            else:
                click.echo(name_pending(session, bodies=bodies, limit=limit))


@cli.command("diarize-captions")
@limit_option
@click.option("--clip-id", default=None, help="one meeting by Granicus clip_id")
def diarize_captions(limit, clip_id):
    """Give caption meetings without speaker marks their speakers from the
    meeting audio, for the bodies in granicus.media.caption_diarize_bodies:
    fetch the MP4's audio track next to the captions, then re-transcribe
    (caption text kept, speaker labels from diarization, voices
    fingerprinted). Residential IP only (Granicus's CDN blocks the cloud).
    Run `embed` and `name-speakers` afterwards."""
    from sqlalchemy import exists, select

    from councilhound.config import JURISDICTION
    from councilhound.db.models import Meeting, TranscriptChunk
    from councilhound.db.session import get_session, stage_lock
    from councilhound.extraction.transcript import captions_have_speakers, transcribe_meeting
    from councilhound.pipeline import fetch_caption_audio

    bodies = JURISDICTION.granicus.media.caption_diarize_bodies
    if not bodies and not clip_id:
        raise click.ClickException("no granicus.media.caption_diarize_bodies in this jurisdiction")
    with stage_lock("transcribe") as held:
        if not held:
            _skipped("diarize-captions")
            return
        with get_session() as session:
            q = select(Meeting).where(Meeting.audio_local_path.like("%.vtt"))
            if clip_id:
                q = q.where(Meeting.granicus_clip_id == clip_id)
            else:
                labelled = exists().where(TranscriptChunk.meeting_id == Meeting.id,
                                          TranscriptChunk.speaker_label.isnot(None))
                q = q.where(Meeting.body.in_(bodies), ~labelled)
            meetings = list(session.scalars(q.order_by(Meeting.meeting_date.desc())))[:limit]
            done = skipped = failed = 0
            for m in meetings:
                if captions_have_speakers(m.audio_local_path):
                    skipped += 1  # the captioner marked the speakers already
                    continue
                try:
                    if not fetch_caption_audio(m):
                        skipped += 1
                        continue
                    n = transcribe_meeting(session, m, force=True)
                    click.echo(f"clip {m.granicus_clip_id} ({m.meeting_date}): {n} chunks")
                    done += 1
                except Exception as exc:
                    session.rollback()
                    click.echo(f"clip {m.granicus_clip_id}: failed: {exc}")
                    failed += 1
            click.echo({"diarized": done, "skipped": skipped, "failed": failed,
                        "candidates": len(meetings)})


@cli.command("fingerprint-voices")
@body_option
@limit_option
def fingerprint_voices(bodies, limit):
    """Backfill voice fingerprints for labelled meetings that have none.
    Local only: fetches Granicus audio and runs pyannote's embedding model."""
    from councilhound.db.session import get_session, stage_lock
    from councilhound.extraction.voices import fingerprint_pending

    with stage_lock("transcribe") as held:  # same GPU + audio as transcription
        if not held:
            _skipped("transcribe")
            return
        with get_session() as session:
            click.echo(fingerprint_pending(session, bodies=bodies, limit=limit))


@cli.command("recording-votes")
@click.option("--clip-id", default=None, help="one meeting by Granicus clip_id (re-asks the model)")
@limit_option
def recording_votes_cmd(clip_id, limit):
    """Estimate votes from meeting recordings where no official record exists
    (extraction.votes_from_recordings); also reads posted official summaries."""
    from sqlalchemy import select

    from councilhound import minutes_index
    from councilhound.db.models import Meeting
    from councilhound.db.session import get_session
    from councilhound.extraction.recording_votes import estimate_meeting, estimate_pending

    with get_session() as session:
        if clip_id:
            meeting = session.scalar(select(Meeting).where(Meeting.granicus_clip_id == str(clip_id)))
            if meeting is None:
                raise click.ClickException(f"no meeting with clip_id {clip_id}")
            click.echo(estimate_meeting(session, meeting, force=True))
            return
        click.echo(f"summaries: {minutes_index.sync(session)}")
        click.echo(estimate_pending(session, limit=limit))


@cli.command("voice-match")
@body_option
@click.option("--clip-id", default=None, help="one meeting by Granicus clip_id")
@click.option("--disagreements", is_flag=True,
              help="list transcript names a strong voice match contradicts; change nothing")
@click.option("--evaluate", is_flag=True,
              help="leave-one-meeting-out accuracy of the rule on stored fingerprints; change "
                   "nothing. Run before changing thresholds or enabling a body")
@click.option("--min-score", type=float, default=None,
              help="with --evaluate: try a different similarity bar")
def voice_match_cmd(bodies, clip_id, disagreements, evaluate, min_score):
    """Name speakers the transcript didn't, by matching voice fingerprints to
    members' and staff voiceprints. No model calls."""
    from sqlalchemy import select

    from councilhound.db.models import Meeting
    from councilhound.db.session import get_session
    from councilhound.extraction import voice_match as vm

    with get_session() as session:
        if evaluate:
            for body in bodies or sorted(vm.VOICE_BODIES):
                r = vm.evaluate(session, body, min_score if min_score is not None else vm.MIN_SCORE)
                click.echo(f"{body} (bar {r['min_score']}): {r['meetings']} meetings")
                click.echo(f"  known speakers held out: {r['known']}; matched {r['matched']}, "
                           f"correct {r['correct']}, wrong {len(r['wrong'])}")
                for w in r["wrong"]:
                    click.echo(f"    WRONG {w}")
                click.echo(f"  named outsiders: {r['outsiders']}; matched to a voiceprint: "
                           f"{r['outsider_same_person']} same person (spelling), "
                           f"{len(r['outsider_different'])} different")
                for o in r["outsider_different"]:
                    click.echo(f"    CHECK {o}")
                click.echo(f"  voice-named (now or on the next run): {r['would_name']}")
            session.rollback()
            return
        if disagreements:
            for body in bodies or sorted(vm.VOICE_BODIES):
                for d in vm.disagreements(session, body):
                    click.echo(d)
            return
        if clip_id:
            meeting = session.scalar(select(Meeting).where(Meeting.granicus_clip_id == clip_id))
            if not meeting:
                raise click.ClickException(f"no meeting with clip_id={clip_id}")
            click.echo(vm.match_meeting(session, meeting))
        else:
            click.echo(vm.match_pending(session, bodies=bodies))


@cli.command("mark-students")
def mark_students_cmd():
    """Re-check every named meeting for speakers who are students (shown as
    "Student", never named). No LLM calls; safe to re-run."""
    from sqlalchemy import select

    from councilhound.db.models import MeetingSpeaker
    from councilhound.db.session import get_session
    from councilhound.extraction.speaker_names import link_chunks, mark_students

    with get_session() as session:
        total = 0
        for meeting_id in session.scalars(select(MeetingSpeaker.meeting_id).distinct()).all():
            n = mark_students(session, meeting_id)
            if n:
                link_chunks(session, meeting_id)
            total += n
        session.commit()
        click.echo(f"{total} speaker(s) marked as students")


@cli.command("set-speaker")
@click.argument("clip_id")
@click.argument("label")
@click.option("--name", default=None, help="name as spoken (omit with --slug to use the entity name)")
@click.option("--slug", default=None, help="link to a person entity by canonical slug")
@click.option("--role", default="other", show_default=True)
@click.option("--unnamed", is_flag=True, help="mark the label deliberately unnamed")
def set_speaker_cmd(clip_id, label, name, slug, role, unnamed):
    """Correct one speaker by hand, e.g. set-speaker 4655 SPEAKER_03 --name "Melanie Shinneberry"
    --role clerk. Hand corrections are public and survive re-runs."""
    from sqlalchemy import select

    from councilhound.db.models import Meeting
    from councilhound.db.session import get_session
    from councilhound.extraction.speaker_names import set_speaker

    if not (name or slug or unnamed):
        raise click.UsageError("give --name, --slug or --unnamed")
    with get_session() as session:
        meeting = session.scalar(select(Meeting).where(Meeting.granicus_clip_id == clip_id))
        if not meeting:
            raise click.ClickException(f"no meeting with clip_id={clip_id}")
        row = set_speaker(session, meeting, label, None if unnamed else name, slug=slug, role=role)
        click.echo(f"{label} -> {row.name or '(unnamed)'} [{row.role}]")


@cli.command("seed-entities")
def seed_entities():
    """Phase 3 setup: seed person entities + aliases from agenda headers."""
    from councilhound.db.session import get_session
    from councilhound.seed import seed_people

    with get_session() as session:
        click.echo(seed_people(session))


@cli.command("dedupe-entities")
@click.option("--apply", "apply_", is_flag=True, help="perform the merges (default: dry-run print)")
def dedupe_entities(apply_):
    """Merge entities whose normalized slug matches an existing entity
    (e.g. 'george-snyder-trail-project' -> 'george-snyder-trail')."""
    from councilhound.db.session import get_session
    from councilhound.dedupe import dedupe_pass

    with get_session() as session:
        proposals = dedupe_pass(session, apply=apply_)
        for p in proposals:
            click.echo(f"{p['action']}: {p['source']} -> {p['target']} ({p['entity_type']})"
                       + (f"  moved {p['moved']}" if apply_ and p["action"] == "merge" else ""))
        click.echo(f"{len(proposals)} action(s) {'applied' if apply_ else 'proposed (use --apply)'}")


@cli.command("merge-entity")
@click.argument("source_slug")
@click.argument("target_slug")
@click.option("--force-cross-type", is_flag=True,
              help="allow merging entities of different types")
def merge_entity(source_slug, target_slug, force_cross_type):
    """Fold SOURCE_SLUG into TARGET_SLUG (mentions, updates, aliases move;
    the old name and slug become aliases of the survivor)."""
    from councilhound.db.session import get_session
    from councilhound.dedupe import merge_entities

    with get_session() as session:
        moved = merge_entities(session, source_slug, target_slug,
                               force_cross_type=force_cross_type)
        session.commit()
        click.echo(f"merged {source_slug} -> {target_slug}: {moved}")


@cli.command("detach-entity")
@click.argument("slug")
@click.option("--clip-id", required=True, help="the meeting, by Granicus clip_id")
@click.option("--item", default=None, help="only unfile from this agenda item label (default: every item)")
def detach_entity_cmd(slug, clip_id, item):
    """Unfile SLUG from the agenda item(s) it was attached to at one meeting,
    keeping it on the meeting timeline. For remarks the extractor filed under
    the wrong item (council comments landing on the last item of the night)."""
    from sqlalchemy import select

    from councilhound.db.models import Meeting
    from councilhound.db.session import get_session
    from councilhound.dedupe import detach_entity

    with get_session() as session:
        meeting = session.scalar(select(Meeting).where(Meeting.granicus_clip_id == str(clip_id)))
        if meeting is None:
            raise click.ClickException(f"no meeting with clip_id {clip_id}")
        moved = detach_entity(session, slug, meeting.id, item_label=item)
        session.commit()
        click.echo(f"detached {slug} from {meeting.title} {meeting.meeting_date}"
                   f"{' item ' + item if item else ''}: {moved}")


@cli.command("purge-entity")
@click.argument("slugs", nargs=-1, required=True)
@click.option("--apply", "apply_", is_flag=True, help="delete (default: dry-run print of what would go)")
def purge_entity_cmd(slugs, apply_):
    """Delete entities that should never have existed — the city itself or
    one of its own bodies extracted as a topic — with their updates,
    mentions, aliases, profiles and wiki rows. The extractor now refuses
    such names (councilhound.bodies.is_self_reference); this cleans up the
    rows made before it did."""
    from councilhound.db.session import get_session
    from councilhound.dedupe import purge_entity

    with get_session() as session:
        for slug in slugs:
            counts = purge_entity(session, slug, apply=apply_)
            click.echo(f"{'purged' if apply_ else 'would purge'} {slug}: {counts}")
        if apply_:
            session.commit()


@cli.command("purge-boilerplate")
@click.option("--apply", "apply_", is_flag=True, help="delete (default: dry-run print of what would go)")
def purge_boilerplate_cmd(apply_):
    """Delete the agenda-furniture topics made before the extractor learned
    to refuse them (procedural.is_not_a_topic: the ADA accommodation notice,
    the moment of silence, the roll call, a bare district name). They are
    already hidden from the directory and feeds; this removes their pages.
    People and official project records are never touched."""
    from councilhound.db.session import get_session
    from councilhound.dedupe import purge_boilerplate

    with get_session() as session:
        purged = purge_boilerplate(session, apply=apply_)
        for slug, entity_type, counts in purged:
            click.echo(f"{'purged' if apply_ else 'would purge'} {slug} [{entity_type}]: {counts}")
        if apply_:
            session.commit()
        click.echo(f"{len(purged)} topic(s) {'purged' if apply_ else 'would be purged (use --apply)'}")


@cli.command("retype-places")
@click.option("--apply", "apply_", is_flag=True, help="retype (default: dry-run print)")
def retype_places_cmd(apply_):
    """Make project entities that are a bare school name ("Daniels Run
    Elementary School") locations, so their status moves leave the Briefing."""
    from councilhound.db.session import get_session
    from councilhound.dedupe import retype_places

    with get_session() as session:
        hits = retype_places(session, apply=apply_)
        for slug, name in hits:
            click.echo(f"{'retyped' if apply_ else 'would retype'} {slug} ({name}) -> location")
        if apply_:
            session.commit()
        click.echo(f"{len(hits)} entit(ies) {'retyped' if apply_ else 'would be retyped (use --apply)'}")


@cli.command("delete-meeting")
@click.option("--clip-id", required=True, help="the meeting to remove, by Granicus clip_id")
@click.option("--replaced-by", default=None,
              help="clip_id of the meeting that supersedes it; non-cascading references move there")
@click.option("--apply", "apply_", is_flag=True, help="delete (default: dry-run print of what would go)")
def delete_meeting_cmd(clip_id, replaced_by, apply_):
    """Delete a meeting the city posted by mistake and pulled from Granicus,
    with everything hanging off it. Nothing re-creates it as long as the clip
    stays out of the Granicus listing."""
    from sqlalchemy import select

    from councilhound.db.models import Meeting
    from councilhound.db.session import get_session
    from councilhound.dedupe import delete_meeting

    with get_session() as session:
        def meeting_id(clip):
            mid = session.scalar(select(Meeting.id).where(Meeting.granicus_clip_id == str(clip)))
            if mid is None:
                raise click.ClickException(f"no meeting with clip_id {clip}")
            return mid

        counts = delete_meeting(session, meeting_id(clip_id),
                                replaced_by=meeting_id(replaced_by) if replaced_by else None,
                                apply=apply_)
        click.echo(f"{'deleted' if apply_ else 'would delete'}: {counts}")
        if apply_:
            session.commit()


@cli.command("merge-entities-batch")
@click.argument("merge_file", type=click.Path(exists=True))
@click.option("--apply", "apply_", is_flag=True, help="perform the merges (default: dry-run print)")
def merge_entities_batch(merge_file, apply_):
    """Apply a curated merge list (JSON: {"merges": [{"source", "target",
    "force_cross_type"?}, ...]}). Idempotent — safe to re-run; already-merged
    and missing slugs are reported and skipped."""
    import json

    from councilhound.db.session import get_session
    from councilhound.dedupe import merge_batch

    with open(merge_file) as fh:
        entries = json.load(fh)["merges"]
    with get_session() as session:
        results = merge_batch(session, entries, apply=apply_)
        for r in results:
            click.echo(f"{r['source']} -> {r['target']}: {r['result']}")
        applied = sum(1 for r in results if r["result"].startswith("merged"))
        click.echo(f"{len(results)} entries; {applied} merged"
                   + ("" if apply_ else " (dry-run — use --apply)"))


@cli.command()
@limit_option
@click.option("--clip-id", default=None, help="structure a single meeting by Granicus clip_id")
@click.option("--force", is_flag=True, help="re-run the LLM even if an extraction exists")
@click.option("--reapply", is_flag=True, help="re-apply stored extractions without calling the LLM")
def structure(limit, clip_id, force, reapply):
    """Phase 3: LLM structuring pass (agenda items, votes, entity timelines)."""
    from sqlalchemy import select

    from councilhound.db.models import Meeting
    from councilhound.db.session import get_session, stage_lock
    from councilhound.extraction.llm_structure import structure_meeting, structure_pending

    with stage_lock("structure") as held:
        if not held:
            _skipped("structure")
            return
        with get_session() as session:
            if clip_id:
                meeting = session.scalar(
                    select(Meeting).where(Meeting.granicus_clip_id == clip_id))
                if not meeting:
                    raise click.ClickException(f"no meeting with clip_id={clip_id}")
                structure_meeting(session, meeting, force=force, reapply_only=reapply)
                click.echo(f"structured meeting {meeting.id} "
                           f"({meeting.title} {meeting.meeting_date})")
            elif reapply:
                from councilhound.db.models import Extraction
                from councilhound.extraction.llm_structure import apply_extraction

                for ext in session.scalars(select(Extraction)).all():
                    meeting = session.get(Meeting, ext.meeting_id)
                    apply_extraction(session, meeting, ext.raw_json)
                session.commit()
                click.echo("re-applied all stored extractions")
            else:
                click.echo(structure_pending(session, limit=limit))


@cli.command()
@limit_option
@click.option("--slug", default=None, help="synthesize one entity's profile by slug")
@click.option("--all", "include_fresh", is_flag=True, help="regenerate even fresh profiles")
def profile(limit, slug, include_fresh):
    """Synthesize entity profiles (summary, open questions, member commentary)."""
    from sqlalchemy import select

    from councilhound.db.models import Entity
    from councilhound.db.session import get_session, stage_lock
    from councilhound.extraction.entity_profile import profile_pending, synthesize_profile

    with stage_lock("profile") as held:
        if not held:
            _skipped("profile")
            return
        with get_session() as session:
            if slug:
                entity = session.scalar(select(Entity).where(Entity.canonical_slug == slug))
                if not entity:
                    raise click.ClickException(f"no entity with slug={slug}")
                synthesize_profile(session, entity)
                click.echo(f"profiled {slug}")
            else:
                click.echo(profile_pending(session, limit=limit,
                                           stale_only=not include_fresh))


@cli.command()
@limit_option
def embed(limit):
    """Phase 4: embed transcript chunks + agenda items for RAG retrieval."""
    from councilhound.db.session import get_session, stage_lock
    from councilhound.embeddings.embed import embed_pending

    with stage_lock("embed") as held:
        if not held:
            _skipped("embed")
            return
        with get_session() as session:
            click.echo(embed_pending(session, limit=limit))


@cli.command()
@click.option("--days", default=14, show_default=True,
              help="look-back window for new/updated meetings")
def daily(days):
    """Phase 6: the nightly job. Discover + fetch recent meetings, then run
    every downstream pass (all idempotent, so re-runs are safe): text
    extraction, transcription, LLM structuring, roster seeding, profile
    refresh, embeddings."""
    import datetime

    from councilhound import pipeline
    from councilhound.config import GRANICUS_VIEW_IDS
    from councilhound.db.session import get_session, stage_lock
    from councilhound.embeddings.embed import embed_pending
    from councilhound.extraction.entity_profile import profile_pending
    from councilhound.extraction.llm_structure import structure_pending
    from councilhound.extraction.speaker_names import name_pending
    from councilhound.extraction.voice_match import match_pending
    from councilhound.extraction.pdf_text import extract_pending
    from councilhound.extraction.transcript import transcribe_pending
    from councilhound.seed import seed_people

    since = datetime.date.today() - datetime.timedelta(days=days)
    with get_session() as session:
        with stage_lock("ingest") as held:
            if not held:
                _skipped("ingest", "ingest:")
            else:
                for view_id in GRANICUS_VIEW_IDS:
                    run = pipeline.run_ingest(session, view_id, since=since)
                    click.echo(f"ingest view {view_id}: {run.meetings_processed} meetings, "
                               f"{len(run.errors or [])} errors")
                    click.echo(f"upcoming view {view_id}: "
                               f"{pipeline.sync_upcoming(session, view_id)}")
                _posted_meetings(session)
                click.echo(f"projects:     {pipeline.sync_projects(session)}")
                _case_changes(session)
        click.echo(f"extract-text: {extract_pending(session)}")
        _run_stage("transcribe", "transcribe:", lambda: transcribe_pending(session))
        _run_stage("structure", "structure:", lambda: structure_pending(session))
        _run_stage("name_speakers", "speakers:", lambda: name_pending(session, since=since))
        _run_stage("voice_match", "voices:", lambda: match_pending(session, since=since))
        _record_votes(session)
        click.echo(f"index-points: {pipeline.link_index_points_pending(session)}")
        click.echo(f"seed:         {seed_people(session)}")
        from councilhound.dedupe import dedupe_pass
        try:
            click.echo(f"dedupe:       {len(dedupe_pass(session, apply=True))} action(s)")
        except Exception:
            # dedupe is housekeeping — it must never cost us the profile,
            # embedding, and notification stages that follow
            session.rollback()
            logging.getLogger(__name__).exception("dedupe pass failed; continuing")
            click.echo("dedupe:       FAILED (see log)")
        from councilhound.geocode import geocode_pending
        click.echo(f"geocode:      {geocode_pending(session)}")
        _shared_model(session)
        _run_stage("profile", "profile:", lambda: profile_pending(session))
        _run_stage("embed", "embed:", lambda: embed_pending(session))
        from councilhound.notify import notify_subscribers
        _run_stage("notify", "notify:", lambda: notify_subscribers(session))


@cli.command()
@click.option("--only", "only", default=None, help="limit to one subscriber address")
@click.option("--replay-days", type=int, default=None,
              help="treat that address's follows as last caught up N days ago (test digests)")
@click.option("--dry-run", is_flag=True, help="print the digests instead of sending; change nothing")
def notify(only, replay_days, dry_run):
    """Send follow digests now. The nightly `daily` run does this for every
    confirmed follow; this is for trying a digest on one address."""
    from councilhound.db.session import get_session
    from councilhound.notify import notify_subscribers

    if replay_days is not None and not only:
        raise click.UsageError("--replay-days needs --only: never rewind everyone's watermarks")
    with get_session() as session:
        click.echo(notify_subscribers(session, only=only, replay_days=replay_days, dry_run=dry_run))


@cli.command()
@click.option("--days", default=5, show_default=True,
              help="look-back window for new/updated meetings")
def catchup(days):
    """Lightweight hourly pass: get newly-posted meetings into the tracker
    fast. Discovers, fetches documents (NOT audio), extracts text, structures,
    links index points, seeds rosters, and embeds — everything cheap. The
    heavy stages (audio download, transcription, profile regeneration) stay on
    the nightly `daily` run, so this exits in seconds when nothing is new."""
    import datetime

    from councilhound import pipeline
    from councilhound.config import GRANICUS_VIEW_IDS
    from councilhound.db.session import get_session, stage_lock
    from councilhound.embeddings.embed import embed_pending
    from councilhound.extraction.llm_structure import structure_pending
    from councilhound.extraction.speaker_names import name_pending
    from councilhound.extraction.voice_match import match_pending
    from councilhound.extraction.pdf_text import extract_pending
    from councilhound.seed import seed_people

    since = datetime.date.today() - datetime.timedelta(days=days)
    with get_session() as session:
        with stage_lock("ingest") as held:
            if not held:
                _skipped("ingest", "ingest:")
            else:
                for view_id in GRANICUS_VIEW_IDS:
                    run = pipeline.run_ingest(session, view_id, since=since, skip_media=True)
                    click.echo(f"ingest view {view_id}: {run.meetings_processed} meetings, "
                               f"{len(run.errors or [])} errors")
                    click.echo(f"upcoming view {view_id}: "
                               f"{pipeline.sync_upcoming(session, view_id)}")
                _posted_meetings(session)
                click.echo(f"projects:     {pipeline.sync_projects(session)}")
                _case_changes(session)
        click.echo(f"extract-text: {extract_pending(session)}")
        _run_stage("structure", "structure:", lambda: structure_pending(session))
        _run_stage("name_speakers", "speakers:", lambda: name_pending(session, since=since))
        _run_stage("voice_match", "voices:", lambda: match_pending(session, since=since))
        _record_votes(session)
        click.echo(f"index-points: {pipeline.link_index_points_pending(session)}")
        click.echo(f"seed:         {seed_people(session)}")
        _shared_model(session)
        _run_stage("embed", "embed:", lambda: embed_pending(session))
        # the weekly briefing is due Friday 5 pm; the hourly pass sends it on time
        from councilhound.notify import notify_subscribers
        _run_stage("notify", "briefing:",
                   lambda: notify_subscribers(session, kinds={"briefing"}))


@cli.command()
@limit_option
def geocode(limit):
    """Geocode location entities (US Census, free) for the map view."""
    from councilhound.db.session import get_session
    from councilhound.geocode import geocode_pending

    with get_session() as session:
        click.echo(geocode_pending(session, limit=limit))


@cli.command()
@view_id_option
def upcoming(view_id):
    """Refresh the upcoming/in-progress events list from Granicus."""
    from councilhound import pipeline
    from councilhound.db.session import get_session

    with get_session() as session:
        click.echo(pipeline.sync_upcoming(session, view_id))


@cli.command()
@click.option("--skip-details", is_flag=True, help="only use list page + ArcGIS fields")
def projects(skip_details):
    """Refresh the jurisdiction's official development-project records
    (projects.adapter in its YAML; a no-op when it has none)."""
    from councilhound import pipeline
    from councilhound.db.session import get_session

    with get_session() as session:
        click.echo(pipeline.sync_projects(session, fetch_details=not skip_details))


@cli.command("normalize-cases")
@click.option("--apply", is_flag=True, help="make the changes (default: report only)")
def normalize_cases(apply):
    """Split entities named after compound case numbers ("RZ-2017-HM-020
    (RZPA-2025-HM-00031)", "PCA-84-L-020-29/CDPA-84-L-020-10") into the cases
    they list, so each links to its official record. Needs
    extraction.case_numbers in the jurisdiction YAML; re-applies stored
    extractions, no model calls."""
    import json

    from councilhound.db.session import get_session
    from councilhound.dedupe import normalize_case_entities

    with get_session() as session:
        click.echo(json.dumps(normalize_case_entities(session, apply=apply), indent=2))


@cli.command("link-cases")
def link_cases_cmd():
    """Report which case numbers the meetings name ("Z-25-00770") would be
    filed with which official project, and on what evidence. The shared
    model applies these links on every run (`shared-model`); this only
    reads. Evidence per projects.case_links in the jurisdiction YAML."""
    import dataclasses
    import json

    from councilhound.case_links import case_links
    from councilhound.db.session import get_session

    with get_session() as session:
        found = case_links(session)
        click.echo(json.dumps([dataclasses.asdict(p) for p in found], indent=2))


@cli.command("retitle-meetings")
@click.option("--apply", is_flag=True, help="make the changes (default: report only)")
def retitle_meetings(apply):
    """Apply granicus.row.title_rewrites to meetings already in the database
    (discovery rewrites the rows it re-scans; this covers the rest). Prints
    each change; no network or model calls."""
    from sqlalchemy import select

    from councilhound.config import JURISDICTION
    from councilhound.db.models import Meeting
    from councilhound.db.session import get_session
    from councilhound.scraper.granicus import rewrite_title

    rewrites = JURISDICTION.granicus.row.title_rewrites
    changed = 0
    with get_session() as session:
        for m in session.scalars(select(Meeting).order_by(Meeting.meeting_date)):
            new = rewrite_title(m.title, rewrites)
            if new != m.title:
                click.echo(f"{m.id} {m.meeting_date}: {m.title!r} -> {new!r}")
                m.title = new
                changed += 1
        if apply:
            session.commit()
        else:
            session.rollback()
    click.echo(f"{changed} meeting titles {'rewritten' if apply else 'would change (dry run)'}")


@cli.command("projects-discover")
@click.argument("url", required=False)
def projects_discover(url):
    """Describe an ArcGIS service or layer (fields, record count, sample
    rows) so an operator can pin projects.params.layer_url / where / fields
    in the jurisdiction YAML. Defaults to the pinned layer, then to any
    params.candidates. Never writes the YAML itself."""
    import json

    from councilhound.config import JURISDICTION
    from councilhound.scraper.arcgis_projects import describe_layer

    params = JURISDICTION.projects.params
    targets = [url] if url else [u for u in [params.get("layer_url"), *params.get("candidates", [])] if u]
    if not targets:
        raise click.UsageError("no URL given and nothing pinned under projects.params")
    for target in targets:
        click.echo(json.dumps(describe_layer(target), indent=2, default=str))


def _shared_model(session) -> None:
    """Rebuild the shared record model (memberships, vote casts, item
    decisions, projects) after votes are recorded and people seeded. Never
    costs the stages after it: a failure is logged and the run goes on."""
    from councilhound import shared_model

    def run():
        r = shared_model.sync(session)
        return {k: {kk: vv for kk, vv in v.items() if not isinstance(vv, list)}
                for k, v in r.items()}

    try:
        _run_stage("shared_model", "shared model:", run)
    except Exception:
        session.rollback()
        logging.getLogger(__name__).exception("shared model sync failed; continuing")
        click.echo("shared model: FAILED (see log)")


@cli.command("shared-model")
@click.option("--apply", "apply_", is_flag=True,
              help="write the rebuilt tables (default: dry run, rolled back)")
def shared_model_cmd(apply_):
    """Rebuild memberships, vote casts, item decisions and project records,
    and report names that resolve to no member or to two."""
    import json

    from councilhound import shared_model
    from councilhound.db.session import get_session

    with get_session() as session:
        result = shared_model.sync(session, apply=apply_)
    click.echo(json.dumps(result, indent=2, default=str))
    if not apply_:
        click.echo("dry run: nothing written (pass --apply)")


def _record_votes(session) -> None:
    """Official summaries first (they replace estimates on re-structuring),
    then votes estimated from recordings for meetings still without any."""
    from councilhound import minutes_index
    from councilhound.extraction.llm_structure import structure_pending
    from councilhound.extraction.recording_votes import estimate_pending

    try:
        found = minutes_index.sync(session)
        click.echo(f"summaries:    {found}")
        if found.get("summaries") or found.get("replaced"):
            _run_stage("structure", "restructure:", lambda: structure_pending(session))
    except Exception:
        session.rollback()
        logging.getLogger(__name__).exception("minutes index failed")
        click.echo("summaries:    FAILED (see log)")
    _run_stage("recording_votes", "rec. votes:", lambda: estimate_pending(session))


def _posted_meetings(session) -> None:
    """Meetings the jurisdiction's own site posts before Granicus lists them."""
    from councilhound import posted_meetings

    try:
        click.echo(f"posted:       {posted_meetings.sync(session)}")
    except Exception:
        session.rollback()
        logging.getLogger(__name__).exception("posted meetings failed")
        click.echo("posted:       FAILED (see log)")


def _case_changes(session) -> None:
    """A case layer (the County) dates its own filings and status moves, and
    ArcGIS is reachable from the cloud, so the map feed refreshes with every
    jobs run. The City's page crawl runs locally instead (project-changes)."""
    from councilhound.config import JURISDICTION

    if JURISDICTION.projects.adapter == "arcgis_feature_layer":
        from councilhound import case_changes

        try:
            click.echo(f"case-changes: {case_changes.sync(session, JURISDICTION.projects.params)}")
        except Exception as exc:  # the feed is not worth failing the run over
            session.rollback()
            click.echo(f"case-changes: failed ({exc})")
    if JURISDICTION.projects.params.get("titles"):
        from councilhound import case_titles

        try:
            from councilhound.scraper.arcgis_projects import _slug

            named = tuple(_slug(lay["slug_prefix"]) + "-"
                          for lay in JURISDICTION.projects.params.get("extra_layers") or []
                          if lay.get("slug_prefix"))
            click.echo(f"case-titles:  {case_titles.write_titles(session, skip_prefixes=named)}")
        except Exception as exc:
            session.rollback()
            click.echo(f"case-titles: failed ({exc})")


@cli.command("project-changes")
@click.option("--slug", default=None, help="one project by its City page slug")
@click.option("--sync-list/--no-sync-list", default=True,
              help="refresh the project list first, so new projects and status moves are caught")
def project_changes_cmd(slug, sync_list):
    """Record what changed on the official projects (the map home page's
    feed). The City: read every project page and diff it against the last
    read (the pages carry no dates; fairfaxva.gov blocks cloud IPs, so run
    locally). An ArcGIS case layer (the County): read each case's status
    and filing dates straight from the layer. No model calls."""
    from councilhound import pipeline
    from councilhound.db.session import get_session
    from councilhound.config import JURISDICTION
    from councilhound.project_changes import crawl

    adapter = JURISDICTION.projects.adapter
    if adapter not in ("fairfaxva_opencities", "arcgis_feature_layer"):
        raise click.UsageError(f"project-changes has no change source for the {adapter} adapter")
    with get_session() as session:
        if sync_list and not slug:
            click.echo(f"projects: {pipeline.sync_projects(session)}")
        if adapter == "arcgis_feature_layer":
            # the County's cases carry their own dates: read the layer, no pages
            # (and title any case whose description is new)
            _case_changes(session)
        else:
            click.echo(f"changes:  {crawl(session, slug=slug)}")


@cli.command("index-points")
@limit_option
def index_points(limit):
    """Link agenda items to the official Granicus video index points."""
    from councilhound import pipeline
    from councilhound.db.session import get_session

    with get_session() as session:
        click.echo(pipeline.link_index_points_pending(session, limit=limit))


@cli.command()
def status():
    """Show ingest progress: meeting counts by status and type."""
    from sqlalchemy import func, select

    from councilhound.db.models import Document, Meeting
    from councilhound.db.session import get_session

    with get_session() as session:
        rows = session.execute(
            select(Meeting.meeting_type, Meeting.status, func.count())
            .group_by(Meeting.meeting_type, Meeting.status)
            .order_by(Meeting.meeting_type)
        ).all()
        for meeting_type, mstatus, count in rows:
            click.echo(f"{meeting_type:28} {mstatus:12} {count}")
        docs = session.execute(
            select(Document.doc_type, func.count(), func.count(Document.local_path))
            .group_by(Document.doc_type)
        ).all()
        for doc_type, total, on_disk in docs:
            click.echo(f"documents/{doc_type:20} {on_disk}/{total} fetched")

        from councilhound.db.models import (
            AgendaItem, Entity, EntityUpdate, Extraction, TranscriptChunk, Vote,
        )
        n_tc_meetings = session.scalar(
            select(func.count(func.distinct(TranscriptChunk.meeting_id))))
        click.echo(f"transcripts: {n_tc_meetings} meetings, "
                   f"{session.scalar(select(func.count(TranscriptChunk.id)))} chunks")
        click.echo(f"extractions: {session.scalar(select(func.count(Extraction.id)))} meetings | "
                   f"agenda_items: {session.scalar(select(func.count(AgendaItem.id)))} | "
                   f"votes: {session.scalar(select(func.count(Vote.id)))} | "
                   f"entity_updates: {session.scalar(select(func.count(EntityUpdate.id)))}")
        ents = session.execute(
            select(Entity.entity_type, func.count()).group_by(Entity.entity_type)
        ).all()
        if ents:
            click.echo("entities: " + ", ".join(f"{t}={c}" for t, c in ents))


# --- impact analysis (councilhound.impact) -------------------------------
# LOCAL-RUN stages: heavy geo deps (requirements-impact.txt) + fairfaxva.gov
# IP-blocking keep these out of the cloud `daily`/`catchup` flows.

jurisdiction_option = click.option(
    "--jurisdiction", default=JURISDICTION_SLUG, show_default=True,
    help="jurisdiction config stem under ingestion/jurisdictions/ (default: $JURISDICTION)",
)


@cli.command("impact-context")
@jurisdiction_option
@click.option("--refresh", default=None, metavar="LAYER",
              help="delete + rebuild one layer (boundary|networks|census|lodes|pois|transit|parcels|all)")
def impact_context(jurisdiction, refresh):
    """Build/refresh the jurisdiction context cache (networks, census, POIs...)."""
    from councilhound.impact.context.build import build_context

    build_context(jurisdiction, refresh=refresh, echo=click.echo)


@cli.command("impact-extract")
@click.argument("slug")
@jurisdiction_option
@click.option("--force", is_flag=True, help="re-extract over an existing evaluation row")
def impact_extract(slug, jurisdiction, force):
    """Extract a ProjectSpec from a city project's documents (LLM + parcel resolution)."""
    from councilhound.db.session import get_session
    from councilhound.impact.evaluate import extract

    with get_session() as session:
        click.echo(extract(session, slug, jurisdiction=jurisdiction, force=force))


@cli.command("impact-confirm")
@click.argument("slug")
@click.option("--file", "spec_path", type=click.Path(exists=True), default=None,
              help="hand-edited spec YAML to confirm (defaults to the emitted one)")
@click.option("--geometry", "geometry_path", type=click.Path(exists=True), default=None,
              help="GeoJSON file (geometry or Feature) to use as the site/corridor "
                   "geometry — the manual override when parcel or street-name "
                   "resolution fails")
@click.option("--yes", is_flag=True, help="skip the interactive review prompt")
def impact_confirm(slug, spec_path, geometry_path, yes):
    """Human-in-the-loop gate: confirm an extracted ProjectSpec."""
    from councilhound.db.session import get_session
    from councilhound.impact.evaluate import confirm

    with get_session() as session:
        click.echo(confirm(session, slug, spec_path=spec_path, assume_yes=yes,
                           geometry_path=geometry_path))


@cli.command("impact-enrich")
@click.argument("slug")
@click.option("--external-estimates", "external", is_flag=True,
              help="extract applicant/staff fiscal estimates for benchmarking")
@click.option("--tenure", is_flag=True,
              help="extract residential tenure (for-sale vs rental)")
def impact_enrich(slug, external, tenure):
    """Backfill narrowly-scoped extracted fields into an existing spec.

    Runs only the requested targeted extraction pass and merges the result,
    leaving every other hand-edited field alone.
    """
    from councilhound.db.session import get_session
    from councilhound.impact.evaluate import enrich

    with get_session() as session:
        click.echo(enrich(session, slug, external=external, tenure=tenure))


@cli.command("impact-probe-luc")
@jurisdiction_option
@click.option("--like", default="%CONDO%", show_default=True,
              help="land-use description wildcard to probe for")
def impact_probe_luc(jurisdiction, like):
    """List assessment land-use codes matching a description pattern.

    WebPro publishes no code list, so run this once and pin the right code
    under `assessment_lucs` in the jurisdiction YAML.
    """
    from councilhound.impact.context.assessments import WebProClient

    for code, description in WebProClient().discover_lucs(like):
        click.echo(f"  {code}  {description}")


@cli.command("impact-reresolve")
@click.argument("slugs", nargs=-1)
@click.option("--all", "all_specs", is_flag=True, help="every extracted evaluation")
@click.option("--apply", "apply_changes", is_flag=True,
              help="write the new parcels/geometry (default: dry-run diff only)")
def impact_reresolve(slugs, all_specs, apply_changes):
    """Re-resolve site parcels for existing specs without re-extracting.

    Recovers the document-stated PINs and re-runs parcel resolution, touching
    only parcels/document_pins/geometry — hand edits elsewhere in the spec
    YAML survive. Dry-run by default.
    """
    from councilhound.db.session import get_session
    from councilhound.impact.evaluate import reresolve

    with get_session() as session:
        click.echo(reresolve(session, slugs=slugs, all_specs=all_specs,
                             apply=apply_changes))


@cli.command("impact-evaluate")
@click.argument("slug")
@click.option("--modules", "module_names", default=None,
              help="comma-separated module list (default: economic,fiscal)")
@click.option("--skip-synthesis", is_flag=True, help="stop after deterministic modules")
@click.option("--force", is_flag=True, help="recompute even if already synthesized")
def impact_evaluate(slug, module_names, skip_synthesis, force):
    """Run analysis modules + report synthesis for a confirmed project."""
    from councilhound.db.session import get_session
    from councilhound.impact.evaluate import evaluate

    modules = tuple(m.strip() for m in module_names.split(",")) if module_names else None
    with get_session() as session:
        click.echo(evaluate(session, slug, modules=modules,
                            skip_synthesis=skip_synthesis, force=force))


@cli.command("impact-push")
@click.argument("slugs", nargs=-1)
@click.option("--all", "push_all", is_flag=True, help="push every synthesized evaluation")
@click.option("--dsn", envvar="IMPACT_PUSH_DATABASE_URL", required=True,
              help="target Postgres DSN (e.g. via `fly proxy` to the prod DB); "
                   "defaults to $IMPACT_PUSH_DATABASE_URL")
def impact_push(slugs, push_all, dsn):
    """Upsert locally synthesized evaluations into the production database."""
    from councilhound.db.session import get_session
    from councilhound.impact.evaluate import push

    with get_session() as session:
        click.echo(push(session, dsn, slugs=slugs, push_all=push_all))


@cli.command("impact-setup-jurisdiction")
@jurisdiction_option
def impact_setup_jurisdiction(jurisdiction):
    """Guided pinning of tax/budget rates + data-source URLs into the YAML."""
    from councilhound.impact.setup import run_setup

    run_setup(jurisdiction, echo=click.echo)


# --- OKF knowledge bundle (councilhound.okf) ------------------------------
# The wiki-style knowledge base: one directory of markdown concept files per
# tracked project (Open Knowledge Format v0.2). Seed once, then the nightly
# flow is refresh -> curate -> lint -> push.

bundle_dir_option = click.option(
    "--bundle-dir", default=None,
    help="bundle root (defaults to $OKF_BUNDLE_DIR)")


def _bundle_dir(value):
    from councilhound.config import OKF_BUNDLE_DIR
    return value or OKF_BUNDLE_DIR


@cli.command("okf-seed")
@bundle_dir_option
@click.option("--slug", "slugs", multiple=True, help="seed specific project slug(s)")
@limit_option
@click.option("--force", is_flag=True, help="re-draft curator pages of existing wikis")
def okf_seed(bundle_dir, slugs, limit, force):
    """One-time draft of project wiki directories from profiles + records."""
    from councilhound.db.session import get_session
    from councilhound.okf.export import seed_bundle

    with get_session() as session:
        click.echo(seed_bundle(session, _bundle_dir(bundle_dir),
                               slugs=list(slugs) or None, limit=limit, force=force))


@cli.command("okf-refresh")
@bundle_dir_option
def okf_refresh(bundle_dir):
    """Deterministic pass: regenerate history.md, indexes, status frontmatter."""
    from councilhound.db.session import get_session
    from councilhound.okf.export import refresh_bundle

    with get_session() as session:
        click.echo(refresh_bundle(session, _bundle_dir(bundle_dir)))


@cli.command("okf-curate")
@bundle_dir_option
@limit_option
def okf_curate(bundle_dir, limit):
    """LLM curator: minimal edits to overview/positions for stale wikis."""
    from councilhound.db.session import get_session
    from councilhound.okf.curate import curate_pending

    with get_session() as session:
        click.echo(curate_pending(session, _bundle_dir(bundle_dir), limit=limit))


@cli.command("okf-lint")
@bundle_dir_option
@click.option("--no-db", is_flag=True, help="skip DB-backed metric-marker checks")
def okf_lint(bundle_dir, no_db):
    """Validate OKF conformance; exits nonzero on problems."""
    from councilhound.okf.lint import lint_bundle

    if no_db:
        problems = lint_bundle(_bundle_dir(bundle_dir))
    else:
        from councilhound.db.session import get_session
        with get_session() as session:
            problems = lint_bundle(_bundle_dir(bundle_dir), session)
    for p in problems:
        click.echo(p)
    if problems:
        raise click.ClickException(f"{len(problems)} problem(s)")
    click.echo("bundle conformant")


@cli.command("okf-verify")
@bundle_dir_option
@click.option("--slug", required=True, help="project wiki directory (canonical slug)")
@click.option("--page", "pages", multiple=True,
              type=click.Choice(["overview", "positions", "impact"]),
              help="page(s) to mark; default: every curator-owned page present")
@click.option("--by", required=True,
              help="who is signing off, as an OKF actor — a person is "
                   "`human:<id>`, which is what makes the page human-reviewed")
def okf_verify(bundle_dir, slug, pages, by):
    """Record that someone confirmed a project's wiki prose against the
    record (OKF v0.2 `verified`). Commit the result; okf-sync mirrors it."""
    from councilhound.okf.export import verify_pages

    try:
        marked = verify_pages(_bundle_dir(bundle_dir), slug, by, list(pages) or None)
    except (ValueError, FileNotFoundError) as exc:
        raise click.ClickException(str(exc))
    if not marked:
        raise click.ClickException(f"no curator-owned pages under projects/{slug}")
    click.echo(f"verified {', '.join(marked)} for {slug} ({by})")


@cli.command("okf-push")
@bundle_dir_option
@click.option("--dsn", envvar="IMPACT_PUSH_DATABASE_URL", default=None,
              help="target Postgres DSN (e.g. via `fly proxy` to the prod DB); "
                   "defaults to the app database")
def okf_push(bundle_dir, dsn):
    """Mirror the bundle into wiki_pages so the API can serve it."""
    from councilhound.okf.push import push_bundle

    if dsn:
        import sqlalchemy as sa
        from sqlalchemy.orm import sessionmaker
        engine = sa.create_engine(dsn)
        session = sessionmaker(bind=engine)()
        try:
            click.echo(push_bundle(session, _bundle_dir(bundle_dir)))
        finally:
            session.close()
            engine.dispose()
    else:
        from councilhound.db.session import get_session
        with get_session() as session:
            click.echo(push_bundle(session, _bundle_dir(bundle_dir)))


@cli.command("okf-sync")
@bundle_dir_option
@click.option("--seed", is_flag=True,
              help="also create wikis for candidate projects that lack one "
                   "(off by default: candidates currently include unmerged "
                   "duplicates of projects that already have a wiki)")
@click.option("--curate/--no-curate", default=True, show_default=True,
              help="run the LLM curator over pages the record has outrun")
@click.option("--curate-limit", type=int, default=None,
              help="cap curator updates this run")
@click.option("--commit/--no-commit", default=True, show_default=True)
@click.option("--push/--no-push", default=True, show_default=True)
def okf_sync(bundle_dir, seed, curate, curate_limit, commit, push):
    """The maintenance loop: refresh -> curate -> lint -> commit -> push."""
    from councilhound.db.session import get_session
    from councilhound.okf.sync import sync_bundle

    with get_session() as session:
        result = sync_bundle(session, _bundle_dir(bundle_dir), seed=seed,
                             curate=curate, curate_limit=curate_limit,
                             commit=commit, push=push)

    for stage in ("seeded", "refreshed", "curated", "pushed"):
        if result.get(stage) is not None:
            click.echo(f"{stage + ':':11} {result[stage]}")
    if result.get("commit"):
        click.echo(f"{'commit:':11} {result['commit']}")

    pending = result.get("unseeded_candidates") or []
    if pending:
        click.echo(f"\n{len(pending)} candidate project(s) have no wiki; "
                   f"review then re-run with --seed:")
        for slug in pending:
            click.echo(f"    {slug}")

    for problem in result.get("lint_problems") or []:
        click.echo(problem, err=True)
    if not result["ok"]:
        raise click.ClickException(result["aborted"])


@cli.command("impact-status")
def impact_status():
    """List impact evaluations and their lifecycle state."""
    from sqlalchemy import select

    from councilhound.db.models import CityProject, ProjectEvaluation
    from councilhound.db.session import get_session

    with get_session() as session:
        rows = session.execute(
            select(CityProject.external_slug, CityProject.name, ProjectEvaluation)
            .join(ProjectEvaluation, ProjectEvaluation.city_project_id == CityProject.id)
            .order_by(CityProject.external_slug)
        ).all()
        if not rows:
            click.echo("no evaluations yet — run impact-extract <slug>")
            return
        for slug, name, ev in rows:
            stamp = ev.synthesized_at or ev.computed_at or ev.confirmed_at or ev.created_at
            click.echo(f"{slug:40} {ev.status:12} {stamp:%Y-%m-%d %H:%M} {name}")


@cli.command("forum-transcribe")
@click.argument("url")
@click.argument("out", type=click.Path(dir_okay=False))
def forum_transcribe(url, out):
    """Download a candidate forum video's audio and transcribe + diarize it
    locally (raw JSON for forum-runs / forum-build)."""
    from councilhound.extraction import forum

    forum.write(out, forum.transcribe_video(url))
    click.echo(out)


@cli.command("forum-runs")
@click.argument("raw", type=click.Path(exists=True, dir_okay=False))
def forum_runs(raw):
    """Print a transcribed forum's speaker runs, start second first, to
    write its plan from."""
    import json

    from councilhound.extraction import forum

    for r in forum.speaker_runs(json.load(open(raw))):
        click.echo(f"{int(r['start']):>5} {r['label']} ({int(r['end'] - r['start'])}s): {r['text']}")


@cli.command("forum-build")
@click.argument("raw", type=click.Path(exists=True, dir_okay=False))
@click.argument("plan", type=click.Path(exists=True, dir_okay=False))
@click.argument("out", type=click.Path(dir_okay=False))
def forum_build(raw, plan, out):
    """Apply a hand-written plan (speakers, questions, cuts) to a raw
    forum transcript -> the API's pinned forum file."""
    import json

    from councilhound.extraction import forum

    data = forum.build(json.load(open(raw)), json.load(open(plan)))
    forum.write(out, data)
    click.echo(f"{len(data['questions'])} questions, {len(data['turns'])} turns -> {out}")


if __name__ == "__main__":
    cli()
