import type { CompanionCase } from "@/lib/api";

/** The other cases one development is filed under (the County's RZ + FDP,
 * PCA + CDPA + FDPA). The project's page carries their history; each links
 * to its own official record. */
export default function CompanionCases({
  cases,
  className = "",
  historyHere = false,
}: {
  cases?: CompanionCase[] | null;
  className?: string;
  /** the page shows the meetings' history, which includes theirs */
  historyHere?: boolean;
}) {
  if (!cases || cases.length === 0) return null;
  return (
    <p className={`text-[13px] text-muted ${className}`}>
      Also filed as{" "}
      {cases.map((c, i) => (
        <span key={c.slug}>
          {i > 0 && (i === cases.length - 1 ? " and " : ", ")}
          <a href={c.detail_url} target="_blank" className="font-semibold underline underline-offset-2 hover:text-ink">
            {c.name}
          </a>
          {c.official_status && <span className="text-muted-soft"> ({c.official_status})</span>}
        </span>
      ))}
      .{historyHere && " Their meeting history is included below."}
    </p>
  );
}
