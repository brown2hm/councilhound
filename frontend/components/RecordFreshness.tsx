import { api, formatDate } from "@/lib/api";
import { bodyLabel, getJurisdiction } from "@/lib/jurisdiction";

function ago(iso: string): string {
  const mins = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (mins < 60) return `${Math.max(1, mins)}m ago`;
  const hours = Math.round(mins / 60);
  if (hours < 48) return `${hours}h ago`;
  return `${Math.round(hours / 24)}d ago`;
}

/** The record's own state, in the footer of every page. A civic archive that
 * can't say when it last looked can't be told apart from one that's broken. */
export default async function RecordFreshness() {
  const [status] = await Promise.all([api.status().catch(() => null), getJurisdiction()]);
  if (!status) return null;

  const { last_run: run, latest_meeting: latest, counts } = status;
  const checkedAt = run?.finished_at ?? run?.started_at ?? null;
  // The daily job runs every 24h; past two cycles the record really is
  // behind, and that is what a reader needs to know. A run that logged a
  // per-meeting error (one agenda not posted yet) still checked everything
  // else, so it isn't news for the footer: the run log keeps it.
  const stale =
    checkedAt !== null && Date.now() - new Date(checkedAt).getTime() > 48 * 3600 * 1000;
  // a run that never wrote finished_at hours later died mid-pass (one
  // that is still going has a recent started_at)
  const unfinished =
    run !== null && !run.finished_at && run.started_at !== null &&
    Date.now() - new Date(run.started_at).getTime() > 6 * 3600 * 1000;
  const degraded = stale || unfinished;

  return (
    <p className={`text-[12px] ${degraded ? "text-tint-rust-text" : "text-muted"}`}>
      {latest ? (
        <>
          Record current through the {formatDate(latest.date)}{" "}
          {bodyLabel(latest.body)} meeting
        </>
      ) : (
        <>No meetings ingested yet</>
      )}
      {checkedAt && <> · last checked {ago(checkedAt)}</>}
      {degraded && <> · updates are running behind</>}
      {counts.meetings > 0 && (
        <>
          {" "}
          · {counts.meetings} meeting{counts.meetings === 1 ? "" : "s"},{" "}
          {counts.meetings_transcribed} transcribed
        </>
      )}
    </p>
  );
}
