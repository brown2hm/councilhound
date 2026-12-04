import Link from "next/link";
import { formatDate, type CouncilDecision } from "@/lib/api";

const STYLES: Record<CouncilDecision["status"], string> = {
  approved: "bg-tint-mint text-tint-mint-text",
  denied: "bg-tint-coral text-tint-coral-text",
};

/** The Council's vote, shown in place of the city's status when the city's
 * project page is behind the meeting record. The city's wording stays
 * visible beside it so the two sources are never blended into one claim. */
export default function CouncilDecisionBadge({
  decision,
  cityStatus,
}: {
  decision: CouncilDecision;
  cityStatus: string | null;
}) {
  return (
    <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
      <Link
        href={`/meetings/${decision.meeting_id}`}
        className={`whitespace-nowrap rounded-full px-3 py-1 text-xs font-semibold hover:underline ${STYLES[decision.status]}`}
        title="Open the meeting where Council voted"
      >
        {decision.status === "approved" ? "Approved" : "Denied"} by Council · {formatDate(decision.date)}
      </Link>
      {cityStatus && (
        <span className="text-xs text-muted">City page still lists “{cityStatus}”</span>
      )}
    </span>
  );
}
