import Image from "next/image";
import Link from "next/link";
import { bodyDot } from "@/components/BodyTag";
import StatusBadge from "@/components/StatusBadge";
import { BODY_LABELS, type UpcomingAgendaTopic, type UpcomingEvent } from "@/lib/api";
import { ASK_SUGGESTIONS, type DocketEntry } from "@/lib/docket";
import { wallClock, when } from "@/components/HomeBand";

// Design options for the band above the map (?strip=a|b|c). Each one gives
// the agendas and the question box their own surface, so they stop reading
// as one strip. Draft: one of these replaces CurrentBand once chosen.

type Props = { docket: DocketEntry[]; today: string };

const meetingHref = (e: UpcomingEvent) => `/meetings/upcoming/${encodeURIComponent(e.event_id)}`;
const bodyName = (e: UpcomingEvent) => (e.body ? BODY_LABELS[e.body] ?? e.body : e.title);
const topicsOf = ({ hearings, rest }: DocketEntry) => [...hearings, ...rest];

function dateParts(e: UpcomingEvent) {
  if (!e.starts_at) return null;
  const d = wallClock(e.starts_at);
  const f = (o: Intl.DateTimeFormatOptions) => d.toLocaleString("en-US", { ...o, timeZone: "UTC" });
  return {
    month: f({ month: "short" }),
    day: f({ day: "numeric" }),
    weekday: f({ weekday: "short" }),
    time: f({ hour: "numeric", minute: "2-digit" }),
  };
}

function Empty({ entry, className = "" }: { entry: DocketEntry; className?: string }) {
  const { detail } = entry;
  return (
    <p className={`text-[13px] ${className}`}>
      {detail && !detail.has_agenda_text ? "Agenda not posted yet" : "Nothing tracked on this agenda"}
    </p>
  );
}

function TopicRows({
  entry,
  max = 3,
  badges = true,
  linkClass = "text-body hover:text-ink",
  moreClass = "text-muted hover:text-ink",
}: {
  entry: DocketEntry;
  max?: number;
  badges?: boolean;
  linkClass?: string;
  moreClass?: string;
}) {
  const topics = topicsOf(entry);
  const shown = topics.slice(0, max);
  const more = topics.length - shown.length;
  if (shown.length === 0) return <Empty entry={entry} className="mt-1 text-muted" />;
  return (
    <ul className="mt-1 text-[13px] leading-snug">
      {shown.map((t: UpcomingAgendaTopic) => (
        <li key={t.slug} className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 py-[2px]">
          <Link
            href={`/topics/${t.slug}`}
            className={`min-w-0 underline-offset-2 hover:underline ${linkClass} ${t.hearing ? "font-semibold" : ""}`}
          >
            {t.name}
          </Link>
          {t.hearing ? (
            <span className="shrink-0 rounded-full bg-tint-rust px-1.5 py-px text-[10px] font-semibold uppercase tracking-[0.5px] text-tint-rust-text">
              hearing
            </span>
          ) : (
            badges && t.current_status && <StatusBadge status={t.current_status} variant="outline" />
          )}
        </li>
      ))}
      {more > 0 && (
        <li className="py-[2px]">
          <Link href={meetingHref(entry.event)} className={`text-[12px] font-semibold underline underline-offset-2 ${moreClass}`}>
            and {more} more
          </Link>
        </li>
      )}
    </ul>
  );
}

function NoMeetings() {
  return <p className="text-[14px] text-body">No council or commission meetings in the next three weeks.</p>;
}

/* ------------------------------------------------------------------ */
/* A. Two cards: a cream agenda card with calendar tiles, and a dark   */
/*    forest Ask panel with the hound.                                 */
/* ------------------------------------------------------------------ */

export function StripCards({ docket, today }: Props) {
  return (
    <div className="grid gap-3 border-b border-hairline bg-soft px-4 py-3 sm:px-6 lg:grid-cols-[minmax(0,1fr)_440px]">
      <section aria-labelledby="coming-up" className="min-w-0 rounded-lg border border-hairline bg-canvas px-4 py-3">
        <div className="mb-2 flex items-baseline justify-between gap-3">
          <h2 id="coming-up" className="text-[12px] font-semibold uppercase tracking-[0.08em] text-muted">
            Coming up on the agendas
          </h2>
          <Link href="/meetings" className="text-[12px] font-semibold text-muted underline underline-offset-2 hover:text-ink">
            All meetings
          </Link>
        </div>
        {docket.length === 0 ? (
          <NoMeetings />
        ) : (
          <ul className="grid gap-x-5 gap-y-3 md:grid-cols-3">
            {docket.map((entry) => {
              const e = entry.event;
              const p = dateParts(e);
              return (
                <li key={e.event_id} className="flex min-w-0 gap-3">
                  <Link
                    href={meetingHref(e)}
                    aria-hidden
                    tabIndex={-1}
                    className="w-[52px] shrink-0 self-start overflow-hidden rounded-md border border-hairline bg-white text-center"
                  >
                    <span className={`block h-1.5 ${bodyDot(e.body)}`} />
                    <span className="block pt-1 text-[10px] font-semibold uppercase tracking-[0.08em] text-muted">
                      {p?.month ?? ""}
                    </span>
                    <span className="block font-display text-[24px] font-medium leading-none text-ink">{p?.day ?? "–"}</span>
                    <span className="block pb-1 pt-0.5 text-[10px] text-muted">{p?.weekday ?? ""}</span>
                  </Link>
                  <div className="min-w-0">
                    <Link href={meetingHref(e)} className="font-semibold text-[13px] text-ink underline-offset-2 hover:underline">
                      {bodyName(e)}
                    </Link>
                    <div className={`text-[12px] ${e.in_progress ? "font-semibold text-tint-rust-text" : "text-muted"}`}>
                      {e.in_progress ? "Live now" : p?.time}
                    </div>
                    <TopicRows entry={entry} />
                  </div>
                </li>
              );
            })}
          </ul>
        )}
        {/* keep the relative day for screen readers and the "today" case */}
        <span className="sr-only">{docket.map((d) => when(d.event, today)).join("; ")}</span>
      </section>

      <section aria-labelledby="ask-home" className="flex min-w-0 flex-col justify-center rounded-lg bg-forest-deep px-4 py-3.5 text-canvas">
        <div className="mb-2 flex items-center gap-2.5">
          <Image src="/brand/hound.png" alt="" width={34} height={30} className="h-7 w-auto" />
          <div>
            <h2 id="ask-home" className="font-display text-[20px] font-medium leading-tight">
              Ask the hound
            </h2>
            <p className="text-[12px] leading-snug text-sage-light">Answers from votes, transcripts and project records, with citations.</p>
          </div>
        </div>
        <form action="/ask" method="get" className="flex items-center gap-2 rounded-md bg-canvas p-1.5 pl-3.5">
          <input
            name="q"
            required
            aria-label="Your question about the city"
            placeholder="What has the council decided about affordable housing?"
            className="min-w-0 flex-1 bg-transparent py-2 text-[16px] text-ink outline-none placeholder:text-muted-soft"
          />
          <button className="min-h-[42px] shrink-0 rounded-md bg-hound px-5 text-sm font-semibold text-canvas hover:brightness-110">
            Ask
          </button>
        </form>
      </section>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* B. A row of meeting tickets tinted by body, and a search-bar pill    */
/*    with sample questions.                                           */
/* ------------------------------------------------------------------ */

const TICKET: Record<string, { bg: string; text: string; rule: string }> = {
  city_council: { bg: "bg-tint-sage", text: "text-tint-sage-text", rule: "border-tint-sage-text/30" },
  planning_commission: { bg: "bg-tint-ochre", text: "text-tint-ochre-text", rule: "border-tint-ochre-text/30" },
  school_board: { bg: "bg-tint-plum", text: "text-tint-plum-text", rule: "border-tint-plum-text/30" },
  prab: { bg: "bg-tint-sage", text: "text-tint-sage-text", rule: "border-tint-sage-text/30" },
  hhcab: { bg: "bg-callout", text: "text-tint-ochre-text", rule: "border-tint-ochre-text/30" },
};
const ticketOf = (body: string | null) => (body && TICKET[body]) || { bg: "bg-card", text: "text-ink", rule: "border-hairline" };

const SHORT_SUGGESTIONS = ["Affordable housing decisions this year", "Accessory dwelling units", "Fairfax Circle Small Area Plan"];

export function StripTickets({ docket, today }: Props) {
  return (
    <div className="grid gap-x-8 gap-y-3 border-b border-hairline bg-canvas px-4 py-3 sm:px-6 lg:grid-cols-[minmax(0,1fr)_440px]">
      <section aria-labelledby="coming-up" className="min-w-0">
        <div className="mb-1.5 flex items-baseline justify-between gap-3">
          <h2 id="coming-up" className="text-[12px] font-semibold uppercase tracking-[0.08em] text-muted">
            Next on the agendas
          </h2>
          <Link href="/meetings" className="text-[12px] font-semibold text-muted underline underline-offset-2 hover:text-ink">
            All meetings
          </Link>
        </div>
        {docket.length === 0 ? (
          <NoMeetings />
        ) : (
          <ul className="-mx-4 flex snap-x scroll-px-4 gap-2.5 overflow-x-auto px-4 pb-1 sm:mx-0 sm:scroll-px-0 sm:px-0">
            {docket.map((entry) => {
              const e = entry.event;
              const p = dateParts(e);
              const t = ticketOf(e.body);
              return (
                <li key={e.event_id} className={`flex min-w-[270px] flex-1 snap-start rounded-lg ${t.bg} ${t.text}`}>
                  <Link
                    href={meetingHref(e)}
                    className={`flex w-[58px] shrink-0 flex-col items-center justify-center border-r-2 border-dashed ${t.rule} py-2 text-center`}
                  >
                    <span className="text-[10px] font-semibold uppercase tracking-[0.08em]">{p?.weekday}</span>
                    <span className="font-display text-[24px] font-medium leading-none">{p?.day}</span>
                    <span className="text-[10px] font-semibold uppercase tracking-[0.08em]">{p?.month}</span>
                  </Link>
                  <div className="min-w-0 flex-1 px-3 py-2">
                    <div className="flex flex-wrap items-baseline justify-between gap-x-2">
                      <Link href={meetingHref(e)} className="text-[13px] font-bold underline-offset-2 hover:underline">
                        {bodyName(e)}
                      </Link>
                      <span className="text-[12px] font-semibold">{e.in_progress ? "Live now" : p?.time}</span>
                    </div>
                    <TopicRows
                      entry={entry}
                      badges={false}
                      linkClass="text-body-strong hover:text-ink"
                      moreClass="hover:text-ink"
                    />
                  </div>
                </li>
              );
            })}
          </ul>
        )}
        <span className="sr-only">{docket.map((d) => when(d.event, today)).join("; ")}</span>
      </section>

      <section aria-labelledby="ask-home" className="flex min-w-0 flex-col justify-center">
        <h2 id="ask-home" className="sr-only">
          Ask the hound
        </h2>
        <form
          action="/ask"
          method="get"
          className="flex h-14 items-center gap-2 rounded-full border-2 border-forest bg-white pl-3 pr-1.5 shadow-[0_2px_10px_rgba(28,42,34,0.08)] focus-within:shadow-[0_0_0_4px_rgba(38,61,50,0.15)]"
        >
          <Image src="/brand/hound.png" alt="" width={34} height={30} className="h-7 w-auto shrink-0" />
          <input
            name="q"
            required
            aria-label="Ask the hound a question about the city"
            placeholder="Ask the hound about anything the City decided…"
            className="min-w-0 flex-1 bg-transparent text-[16px] text-ink outline-none placeholder:text-muted-soft"
          />
          <button className="h-10 shrink-0 rounded-full bg-forest px-5 text-sm font-semibold text-canvas hover:bg-forest-deep">
            Ask
          </button>
        </form>
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          <span className="text-[12px] text-muted">Try:</span>
          {SHORT_SUGGESTIONS.map((label, i) => (
            <Link
              key={label}
              href={`/ask?q=${encodeURIComponent(ASK_SUGGESTIONS[i])}`}
              className="rounded-full border border-hairline bg-soft px-2.5 py-1 text-[12px] text-body hover:border-forest hover:text-ink"
            >
              {label}
            </Link>
          ))}
        </div>
      </section>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* C. Editorial: a serif agenda column with an ochre rule, a vertical   */
/*    divider, and a sans Ask column with a forest rule and an          */
/*    underlined input.                                                 */
/* ------------------------------------------------------------------ */

function CalendarIcon() {
  return (
    <svg aria-hidden viewBox="0 0 20 20" className="h-[18px] w-[18px] text-ochre" fill="none" stroke="currentColor" strokeWidth="1.8">
      <rect x="2.5" y="4" width="15" height="13.5" rx="1.5" />
      <path d="M2.5 8.5h15M6.5 2v4M13.5 2v4" strokeLinecap="round" />
    </svg>
  );
}

export function StripEditorial({ docket, today }: Props) {
  return (
    <div className="grid border-b border-hairline bg-canvas px-4 py-3.5 sm:px-6 lg:grid-cols-[minmax(0,1fr)_1px_400px] lg:gap-x-8">
      <section aria-labelledby="coming-up" className="min-w-0">
        <div className="mb-2 flex items-end justify-between gap-3">
          <div>
            <h2 id="coming-up" className="flex items-center gap-2 font-display text-[21px] font-medium leading-none text-ink">
              <CalendarIcon />
              On the agendas
            </h2>
            <span aria-hidden className="mt-1.5 block h-[3px] w-12 rounded-full bg-ochre" />
          </div>
          <Link href="/meetings" className="text-[12px] font-semibold text-muted underline underline-offset-2 hover:text-ink">
            All meetings
          </Link>
        </div>
        {docket.length === 0 ? (
          <NoMeetings />
        ) : (
          <ul className="grid gap-x-6 gap-y-3 md:grid-cols-3">
            {docket.map((entry) => {
              const e = entry.event;
              return (
                <li key={e.event_id} className="min-w-0">
                  <Link href={meetingHref(e)} className="flex items-center gap-1.5 font-display text-[16px] font-medium text-ink underline-offset-2 hover:underline">
                    {e.body && <span aria-hidden className={`h-2 w-2 shrink-0 rounded-full ${bodyDot(e.body)}`} />}
                    {bodyName(e)}
                  </Link>
                  <div className={`text-[12px] italic ${e.in_progress ? "font-semibold not-italic text-tint-rust-text" : "text-muted"}`}>
                    {when(e, today)}
                  </div>
                  <TopicRows entry={entry} />
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <span aria-hidden className="hidden bg-hairline lg:block" />
      <span aria-hidden className="my-3 block h-px bg-hairline lg:hidden" />

      <section aria-labelledby="ask-home" className="flex min-w-0 flex-col justify-center">
        <div className="mb-1">
          <h2 id="ask-home" className="flex items-center gap-2 text-[13px] font-bold uppercase tracking-[0.12em] text-forest">
            <Image src="/brand/hound.png" alt="" width={34} height={30} className="h-[18px] w-auto" />
            Ask the hound
          </h2>
          <span aria-hidden className="mt-1.5 block h-[3px] w-12 rounded-full bg-forest" />
        </div>
        <p className="mb-1 mt-1.5 text-[14px] font-medium text-body-strong">Got a question about City business? The hound reads the record and cites it.</p>
        <form action="/ask" method="get" className="flex items-center gap-3 border-b-2 border-forest focus-within:border-hound">
          <input
            name="q"
            required
            aria-label="Your question about the city"
            placeholder="What has the council decided about affordable housing?"
            className="min-w-0 flex-1 bg-transparent py-2 text-[16px] text-ink outline-none placeholder:text-muted-soft"
          />
          <button className="shrink-0 py-2 text-[14px] font-bold uppercase tracking-[0.08em] text-forest hover:text-hound">
            Ask →
          </button>
        </form>
      </section>
    </div>
  );
}
