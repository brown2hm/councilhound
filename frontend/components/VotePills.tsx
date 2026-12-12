import type { VoteInfo } from "@/lib/api";
import { motionOutcome, outcomeWord } from "@/lib/motions";

// Glyph + tint per vote so the outcome survives color-blindness and grayscale.
const PILL: Record<string, { cls: string; glyph: string }> = {
  yes: { cls: "bg-tint-sage text-tint-sage-text", glyph: "✓" },
  no: { cls: "bg-tint-rust text-tint-rust-text", glyph: "✕" },
  abstain: { cls: "bg-tint-ochre text-tint-ochre-text", glyph: "–" },
  absent: { cls: "bg-card text-muted-soft", glyph: "·" },
};

const RESULT_CLS: Record<string, string> = {
  passed: "text-tint-sage-text",
  approved: "text-tint-sage-text",
  failed: "text-tint-rust-text",
  denied: "text-tint-rust-text",
};

export function VotePills({ breakdown }: { breakdown: Record<string, string> }) {
  const entries = Object.entries(breakdown ?? {});
  if (entries.length === 0) return null;
  return (
    <div className="mt-2 flex flex-wrap gap-1.5">
      {entries.map(([member, vote]) => {
        const pill = PILL[vote] ?? { cls: "bg-card text-body", glyph: "" };
        return (
          <span
            key={member}
            title={`${member}: ${vote}`}
            className={`whitespace-nowrap rounded-full px-2.5 py-1 text-xs font-semibold leading-none ${pill.cls}`}
          >
            {pill.glyph} {member}
          </span>
        );
      })}
    </div>
  );
}

export default function VoteBlock({ vote }: { vote: VoteInfo }) {
  const result = motionOutcome(vote);
  return (
    <div className="mt-2 rounded-xl bg-soft p-3 px-3.5 text-sm">
      <span
        className={`mr-2 font-semibold ${RESULT_CLS[result ?? ""] ?? "text-tint-ochre-text"}`}
      >
        {outcomeWord(result).toLowerCase()}
      </span>
      {vote.description}
      <VotePills breakdown={vote.vote_breakdown} />
    </div>
  );
}
