import type { AgendaItemInfo, ItemDecision, VoteInfo } from "@/lib/api";

// What an agenda item decided comes from the API (item_decisions): a carried
// motion to deny is "denied", and a failed amendment does not decide an item
// whose main motion passed. These helpers only word and colour it.

export type Outcome = ItemDecision["outcome"];

/** The motion that decided the item, else its first. */
export function decidingVote(item: AgendaItemInfo): VoteInfo {
  const id = item.decision?.deciding_vote_id;
  return item.votes.find((v) => v.id === id) ?? item.votes[0];
}

/** One motion's own effect: a carried motion to deny reads denied. */
export function motionOutcome(vote: VoteInfo): Outcome {
  if (vote.motion_result === "deferred") return "deferred";
  if (vote.motion_result !== "passed") return "failed";
  if (vote.direction === "deny") return "denied";
  if (vote.direction === "defer") return "deferred";
  if (vote.direction === "withdraw") return "withdrawn";
  return "approved";
}

const WORD: Record<string, string> = {
  approved: "Approved",
  denied: "Denied",
  deferred: "Deferred",
  failed: "Failed",
  withdrawn: "Withdrawn",
  heard: "Heard",
};

export function outcomeWord(o: Outcome | null | undefined): string {
  return (o && WORD[o]) ?? "Vote recorded";
}

/** ✓ for approved, ✕ for denied or failed, · for the rest. */
export function outcomeTone(o: Outcome | null | undefined): "good" | "bad" | "neutral" {
  return o === "approved" ? "good" : o === "denied" || o === "failed" ? "bad" : "neutral";
}

/** On a carried motion to deny, the members voting no were voting to approve. */
export function dissentLabel(o: Outcome | null | undefined): string {
  return o === "denied" ? "Voting to approve" : "Voting no";
}
