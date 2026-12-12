import Link from "next/link";
import { formatDate, type CouncilDecision } from "@/lib/api";
import { bodyLabel, jurisdiction } from "@/lib/jurisdiction";

const STYLES: Record<CouncilDecision["status"], string> = {
  approved: "bg-tint-sage text-tint-sage-text",
  denied: "bg-tint-rust text-tint-rust-text",
};

/** The deciding body's vote (City Council, Board of Supervisors), shown in
 * place of the official status when the official record is behind the
 * meeting record. The official wording stays visible beside it so the two
 * sources are never blended into one claim. */
export default function CouncilDecisionBadge({
  decision,
  cityStatus,
}: {
  decision: CouncilDecision;
  cityStatus: string | null;
}) {
  const body = decision.body_label || bodyLabel(decision.body) || "Council";
  const noun = jurisdiction()?.identity.noun ?? "city";
  const record = noun === "city" ? "City page" : `${noun[0].toUpperCase()}${noun.slice(1)} record`;
  return (
    <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
      <Link
        href={`/meetings/${decision.meeting_id}`}
        className={`whitespace-nowrap rounded-full px-3 py-1 text-xs font-semibold hover:underline ${STYLES[decision.status]}`}
        title={`Open the meeting where the ${body} voted`}
      >
        {decision.status === "approved" ? "Approved" : "Denied"} by {body} · {formatDate(decision.date)}
      </Link>
      {decision.estimated && (
        <span className="text-xs text-muted" title="The vote is read from the meeting recording until the official summary is posted.">
          Estimated from the recording
        </span>
      )}
      {cityStatus && (
        <span className="text-xs text-muted">{record} still lists “{cityStatus}”</span>
      )}
    </span>
  );
}
