import Link from "next/link";
import { bodyDot, getJurisdiction, hasElection, legislativeBody } from "@/lib/jurisdiction";
import { api, formatDate, seatLabel, type MemberRecordStatus, type MemberSummary } from "@/lib/api";
import { subjectOf } from "@/lib/subject";

export async function generateMetadata() {
  const j = await getJurisdiction();
  return {
    title: "Members",
    description:
      `${j.identity.short_name} members of the ${j.identity.legislative_body_label} and its commissions and boards: how each one votes, how often, and where they last said no, parsed from meeting records and rosters.`,
  };
}

export const dynamic = "force-dynamic";

// the legislative body's roster roles (Mayor/Councilmember; Chairman/Supervisor)
const isCouncil = (m: MemberSummary) => m.roles.some((r) => (legislativeBody()?.roles ?? []).includes(r));
const isSchoolBoard = (m: MemberSummary) => m.roles.some((r) => r.startsWith("School Board"));
// a City-of-Fairfax fact: the mayor votes only to break a tie
const isMayor = (m: MemberSummary) => m.roles.includes("Mayor");

function split(m: MemberSummary) {
  const s = m.vote_stats ?? {};
  const yes = s.yes ?? 0;
  const no = s.no ?? 0;
  const away = (s.absent ?? 0) + (s.abstain ?? 0);
  const total = Math.max(1, yes + no + away);
  return { yes, no, away, pct: (n: number) => `${(100 * n) / total}%` };
}

function SplitBar({ m }: { m: MemberSummary }) {
  const { yes, no, away, pct } = split(m);
  if (m.votes_cast === 0) return <span className="text-[13px] text-muted-soft">No recorded votes</span>;
  return (
    <div>
      <div
        className="flex h-2 w-[140px] overflow-hidden rounded-full bg-strong"
        role="img"
        aria-label={`${yes} yes, ${no} no, ${away} absent or abstained`}
      >
        <span className="bg-forest" style={{ width: pct(yes) }} />
        <span className="bg-hound" style={{ width: pct(no) }} />
        <span className="bg-strong" style={{ width: pct(away) }} />
      </div>
      <div className="mt-1 text-[12px] tabular-nums text-muted">
        {yes} yes · {no} no · {away} absent
      </div>
    </div>
  );
}

function Legend() {
  const items = [
    ["bg-forest", "yes"],
    ["bg-hound", "no"],
    ["bg-strong", "absent or abstained"],
  ];
  return (
    <span className="flex flex-wrap gap-3.5 text-[12px] text-muted">
      {items.map(([cls, label]) => (
        <span key={label} className="inline-flex items-center gap-1.5">
          <span aria-hidden className={`inline-block h-2.5 w-2.5 rounded-[3px] ${cls}`} />
          {label}
        </span>
      ))}
    </span>
  );
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** How current a body's vote record is: where the official record stops,
 * how many later meetings count only estimates from the recording, and
 * how many have no votes on record at all. Nothing when it is complete. */
function RecordNote({ status }: { status?: MemberRecordStatus }) {
  if (!status || (status.estimated_meetings === 0 && status.unrecorded_meetings === 0)) return null;
  const parts: string[] = [];
  if (status.estimated_meetings > 0) {
    parts.push(
      status.official_through
        ? `The official record of ${status.label} votes is posted only through ${formatDate(status.official_through)}.`
        : `No official record of ${status.label} votes has been posted yet.`,
    );
    const n = status.estimated_meetings;
    const which = status.official_through
      ? n === 1 ? "the meeting since" : `the ${n} meetings since`
      : plural(n, "meeting", "meetings");
    const through = status.estimated_through ? `, through ${formatDate(status.estimated_through)},` : "";
    parts.push(
      `Votes from ${which}${through} are estimated from the meeting recordings; they count here and are replaced when the official record is posted.`,
    );
  }
  if (status.unrecorded_meetings > 0 && status.unrecorded_latest) {
    parts.push(
      `${plural(status.unrecorded_meetings, `later ${status.label} meeting`, `later ${status.label} meetings`)}, the latest on ${formatDate(
        status.unrecorded_latest,
      )}, ${status.unrecorded_meetings === 1 ? "has" : "have"} no votes on record yet.`,
    );
  }
  return <p className="mb-3 max-w-[76ch] text-[13px] text-muted">{parts.join(" ")}</p>;
}

function Th({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return (
    <th
      className={`whitespace-nowrap border-b border-ink px-3 pb-2 text-left text-[11px] font-semibold uppercase tracking-[1px] text-muted first:pl-0 last:pr-0 ${className}`}
    >
      {children}
    </th>
  );
}

const dayAfter = (iso: string) => {
  const d = new Date(iso + "T12:00:00");
  d.setDate(d.getDate() + 1);
  return d.toISOString().slice(0, 10);
};

/** The seat's own note once its election is decided ("Elected Mayor on
 * November 3 2026; takes office January 1 2027"), so the roster doesn't read
 * as if nothing happened. */
function electionNote(m: MemberSummary): string | null {
  const t = m.term;
  if (!t?.seat_note || !t.ballot_date) return null;
  const today = new Date().toISOString().slice(0, 10);
  return t.ballot_date < today && /elect|reelect|did not seek|leaves office/i.test(t.seat_note) ? t.seat_note : null;
}

/** Between an election and the day the new terms start, say so above the
 * roster: the people listed still serve, and who takes over is elsewhere. */
function TransitionNote({ list, election }: { list: MemberSummary[]; election: boolean }) {
  const today = new Date().toISOString().slice(0, 10);
  const t = list.map((m) => m.term).find((x) => x?.ballot_date && x.term_ends && x.selection === "elected");
  if (!t?.ballot_date || !t.term_ends || !(t.ballot_date < today && today <= t.term_ends)) return null;
  return (
    <p className="mb-3 max-w-[76ch] border-l-2 border-ochre pl-3 text-[13px] leading-snug text-body">
      {t.seats_up ?? "These seats"} were on the {formatDate(t.ballot_date)} ballot. The members below serve through{" "}
      {formatDate(t.term_ends)}; those elected take office {formatDate(dayAfter(t.term_ends))}.
      {election && (
        <>
          {" "}
          <Link href="/election" className="font-semibold underline underline-offset-2 hover:text-ink">
            See who was elected
          </Link>
          .
        </>
      )}
    </p>
  );
}

function RecordTable({ list, dot }: { list: MemberSummary[]; dot: string }) {
  return (
    <>
    {/* phones: one stacked entry per member; a six-column table can't be read at that width */}
    <ul className="divide-y divide-hairline border-b border-hairline md:hidden">
      {list.map((m) => (
        <li key={m.slug} className="py-3.5">
          <Link href={`/members/${m.slug}`} className="text-base font-semibold underline-offset-2 hover:underline">
            <span aria-hidden className={`mr-1.5 inline-block h-2 w-2 rounded-full ${dot}`} />
            {m.name}
          </Link>
          <div className="text-[12px] text-muted">
            {[...m.roles, seatLabel(m.district)].filter(Boolean).join(" · ")}
            {isMayor(m) && <span className="text-muted-soft"> · votes only to break a tie</span>}
          </div>
          {electionNote(m) && <div className="mt-0.5 text-[12px] leading-snug text-body">{electionNote(m)}</div>}
          <div className="mt-2 flex items-baseline gap-x-4 text-[13px] text-body">
            <span>
              <span className="text-[15px] font-semibold tabular-nums text-ink">{m.votes_cast}</span> votes
              {(m.votes_estimated ?? 0) > 0 && (
                <span className="text-muted"> ({m.votes_estimated === m.votes_cast ? "all" : m.votes_estimated} estimated)</span>
              )}
            </span>
            {m.with_outcome_pct !== null && (
              <span>
                <span className="text-[15px] font-semibold tabular-nums text-ink">{m.with_outcome_pct}%</span> with the outcome
              </span>
            )}
          </div>
          <div className="mt-1.5 max-w-[320px]">
            <SplitBar m={m} />
          </div>
          <div className="mt-1.5 text-[13px] leading-snug">
            <span className="text-muted">Last no vote: </span>
            {m.last_no ? (
              <Link href={`/meetings/${m.last_no.meeting_id}`} className="underline-offset-2 hover:underline">
                <span className="tabular-nums">{formatDate(m.last_no.date)}</span>
                {" · "}
                {subjectOf(m.last_no.subject)}
                {m.last_no.estimated && <span className="text-muted"> (estimated)</span>}
              </Link>
            ) : (
              <span className="text-muted-soft">none on record</span>
            )}
          </div>
        </li>
      ))}
    </ul>
    <div className="hidden overflow-x-auto md:block">
      <table className="w-full border-collapse text-sm">
        <thead>
          <tr>
            <Th className="w-[26%]">Member</Th>
            <Th className="text-right">Votes</Th>
            <Th className="hidden md:table-cell">Split</Th>
            <Th className="text-right">With the outcome</Th>
            <Th className="w-[34%]">Last no vote</Th>
            <Th className="hidden text-right md:table-cell">Last vote</Th>
          </tr>
        </thead>
        <tbody>
          {list.map((m) => (
            <tr key={m.slug} className="border-b border-hairline align-top hover:bg-soft">
              <td className="py-3 pr-3">
                <Link href={`/members/${m.slug}`} className="text-base font-semibold underline-offset-2 hover:underline">
                  <span aria-hidden className={`mr-1.5 inline-block h-2 w-2 rounded-full ${dot}`} />
                  {m.name}
                </Link>
                <div className="text-[12px] text-muted">
                  {[...m.roles, seatLabel(m.district)].filter(Boolean).join(" · ")}
                  {isMayor(m) && <span className="text-muted-soft"> · votes only to break a tie</span>}
                </div>
                {electionNote(m) && <div className="mt-0.5 max-w-[42ch] text-[12px] leading-snug text-body">{electionNote(m)}</div>}
              </td>
              <td className="px-3 py-3 text-right text-[15px] tabular-nums">
                {m.votes_cast}
                {(m.votes_estimated ?? 0) > 0 && (
                  <div className="whitespace-nowrap text-[11px] text-muted">
                    {m.votes_estimated === m.votes_cast ? "all" : m.votes_estimated} estimated
                  </div>
                )}
              </td>
              <td className="hidden px-3 py-3 md:table-cell">
                <SplitBar m={m} />
              </td>
              <td className="px-3 py-3 text-right text-[15px] tabular-nums">
                {m.with_outcome_pct === null ? <span className="text-muted-soft">—</span> : `${m.with_outcome_pct}%`}
              </td>
              <td className="px-3 py-3">
                {m.last_no ? (
                  <Link href={`/meetings/${m.last_no.meeting_id}`} className="underline-offset-2 hover:underline">
                    <span className="tabular-nums text-muted">{formatDate(m.last_no.date)}</span>
                    {" · "}
                    {subjectOf(m.last_no.subject)}
                    {m.last_no.estimated && <span className="text-muted"> (estimated)</span>}
                  </Link>
                ) : (
                  <span className="text-muted-soft">none on record</span>
                )}
              </td>
              <td className="hidden whitespace-nowrap py-3 pl-3 text-right text-[13px] tabular-nums text-muted md:table-cell">
                {m.last_vote ? formatDate(m.last_vote) : "—"}
                {m.last_vote && m.last_vote_estimated && <div className="text-[11px]">estimated</div>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
    </>
  );
}

export default async function MembersPage() {
  const [j, members, statuses] = await Promise.all([
    getJurisdiction(),
    api.members(),
    // an API without the endpoint yet just shows no notes
    api.memberRecordStatus().catch(() => [] as MemberRecordStatus[]),
  ]);
  const statusOf = (key?: string) => statuses.find((s) => s.body === key);
  const legislative = j.bodies[0];
  const others = j.bodies.slice(1).filter((b) => (b.roles ?? []).length && !b.roles.some((r) => r.startsWith("School Board")));
  const othersTitle = others.length ? `${others[0].label}${others.length > 1 || j.bodies.length > 2 ? " & boards" : ""}` : "Commissions & boards";
  const current = members.filter((m) => m.is_current);
  const council = current.filter(isCouncil);
  const schoolBoard = current.filter((m) => !isCouncil(m) && isSchoolBoard(m));
  const commission = current.filter((m) => !isCouncil(m) && !isSchoolBoard(m));
  const former = members.filter((m) => !m.is_current);

  return (
    <div className="mx-auto max-w-[1280px] px-4 pb-16 pt-8 sm:px-8">
      <h1 className="font-display mb-1 text-[32px] font-medium tracking-[-0.4px]">Members</h1>
      <p className="mb-7 max-w-[76ch] text-sm text-muted">
        Voting records and recorded positions, parsed from meeting minutes and rosters. Where the official record
        isn&apos;t posted yet, votes are estimated from the meeting recording and marked &ldquo;estimated&rdquo;.
        &ldquo;With the outcome&rdquo; is the share of a member&apos;s yes and no votes cast on the side that won.
        {j.districts && (
          <>
            {" "}
            <Link href="/nearby" className="font-semibold text-ink underline underline-offset-2">
              Find your {j.districts.label.toLowerCase()}
            </Link>{" "}
            from an address.
          </>
        )}
      </p>

      <section className="mb-10">
        <div className="mb-2.5 flex flex-wrap items-baseline justify-between gap-3">
          <h2 className="flex items-center gap-2 font-display text-[22px] font-medium tracking-[-0.2px]">
            <span aria-hidden className={`h-2.5 w-2.5 rounded-full ${bodyDot(legislative?.key)}`} /> {legislative?.label ?? "Council"}
          </h2>
          <Legend />
        </div>
        <RecordNote status={statusOf(legislative?.key)} />
        <TransitionNote list={council} election={hasElection()} />
        <RecordTable list={council} dot={bodyDot(legislative?.key)} />
      </section>

      <section className="mb-10">
        <h2 className="mb-2.5 flex items-center gap-2 font-display text-[22px] font-medium tracking-[-0.2px]">
          <span aria-hidden className={`h-2.5 w-2.5 rounded-full ${bodyDot(others[0]?.key)}`} /> {othersTitle}
        </h2>
        {others.map((b) => (
          <RecordNote key={b.key} status={statusOf(b.key)} />
        ))}
        <RecordTable list={commission} dot={bodyDot(others[0]?.key)} />
      </section>

      {schoolBoard.length > 0 && (
        <section className="mb-10">
          <h2 className="mb-2.5 flex items-center gap-2 font-display text-[22px] font-medium tracking-[-0.2px]">
            <span aria-hidden className="h-2.5 w-2.5 rounded-full bg-plum" /> School Board
          </h2>
          <RecordTable list={schoolBoard} dot="bg-plum" />
        </section>
      )}

      {former.length > 0 && (
        <section>
          <h2 className="mb-0.5 text-lg font-semibold text-muted">Former members</h2>
          <p className="mb-2.5 text-[13px] text-muted">No longer on the roster; their voting history stays on the record.</p>
          <div className="grid gap-x-8 gap-y-1 sm:grid-cols-2 lg:grid-cols-3">
            {former.map((m) => (
              <Link
                key={m.slug}
                href={`/members/${m.slug}`}
                className="flex items-baseline justify-between gap-2 border-b border-hairline py-1.5 text-sm hover:bg-soft"
              >
                <span>
                  <span className="font-semibold">{m.name}</span>{" "}
                  <span className="text-[12px] text-muted">{m.roles[0] ?? "Member"}</span>
                </span>
                <span className="whitespace-nowrap text-[12px] tabular-nums text-muted">
                  {m.votes_cast} votes{m.last_vote ? ` · to ${formatDate(m.last_vote)}` : ""}
                </span>
              </Link>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
