import type { VoteInfo } from "@/lib/api";

// What an agenda item decided, read from its motions. Mirrors
// api/app/motions.py: a carried motion to deny is a denial, and a failed
// amendment does not decide an item whose main motion then passed.

const SIDE = /^\s*(?:motion\s+to\s+)?(?:amendment|amend\b|substitute|friendly amendment|reconsider|table\b|call the question)/i;
const DENY = /^\s*(?:motion\s+to\s+)?(?:recommend(?:ed|s)?\s+)?(?:deny|denial|disapprov)/i;
const DEFER = /^\s*(?:motion\s+to\s+)?(?:recommend(?:ed|s)?\s+)?(?:defer|postpone)/i;

/** The motion that decides the item: the last carried main motion, else the
 * first main motion, else the first motion. */
export function primaryVote(votes: VoteInfo[]): VoteInfo {
  const main = votes.filter((v) => !SIDE.test(v.description ?? ""));
  const pool = main.length ? main : votes;
  const carried = pool.filter((v) => v.motion_result === "passed");
  return carried.length ? carried[carried.length - 1] : pool[0];
}

export type Decision = "passed" | "failed" | "denied" | "deferred" | string | null;

/** 'denied' or 'deferred' for a carried motion to deny or defer, else the
 * motion's own result. */
export function decisionOf(vote: VoteInfo): Decision {
  if (vote.motion_result === "passed") {
    if (DENY.test(vote.description ?? "")) return "denied";
    if (DEFER.test(vote.description ?? "")) return "deferred";
  }
  return vote.motion_result;
}

/** "Denied", "Passed", "Failed", … for a result line. */
export function decisionWord(d: Decision): string {
  if (!d) return "Vote recorded";
  return d.charAt(0).toUpperCase() + d.slice(1);
}

/** On a carried motion to deny, the members voting no were voting to approve. */
export function dissentLabel(d: Decision): string {
  return d === "denied" ? "Voting to approve" : "Voting no";
}

/** Proclamations, recognitions and presentations: on the record, but not
 * what a resident opens a meeting to find. Listed after the decisions. */
export function isCeremonial(label: string | null, title: string | null): boolean {
  const t = `${label ?? ""} ${title ?? ""}`;
  return /^\s*presentations?\b/i.test(label ?? "") || /\b(proclamation|resolution (?:of|to) (?:recogni|honor)|resolution\s*[–-]\s*recogni|recognition of|to recognize|to honor)\b/i.test(t);
}
