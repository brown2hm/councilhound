import Image from "next/image";
import Link from "next/link";
import { type UpcomingAgendaTopic, type UpcomingEvent } from "@/lib/api";
import { askSuggestions, dayOf, daysBetween, type DocketEntry } from "@/lib/docket";
import { bodyColor, bodyLabel, jurisdiction } from "@/lib/jurisdiction";

// The band above the map: one slim row, so the map keeps the screen. The next
// agendas are tickets (a date stub tinted by body, the agenda on one line) and
// the question box sits beside them. On phones the tickets scroll sideways and
// the question box is left to the header, so the map starts near the top.

// starts_at is the jurisdiction's wall-clock time with no zone ("2026-12-14T19:00:00").
// Read and print it as UTC so it comes out unchanged on any server; converting
// it to Eastern on a UTC box would shift 7 PM to 2 PM.
const wallClock = (iso: string) => new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + "Z");
const fmt = (iso: string, o: Intl.DateTimeFormatOptions) => wallClock(iso).toLocaleString("en-US", { ...o, timeZone: "UTC" });

/** "7:00 PM", or "Today · 7:00 PM" / "Tomorrow · 7:00 PM" when it is that close. */
function timeLine(e: UpcomingEvent, today: string): string {
  if (e.in_progress) return "Live now";
  if (!e.starts_at) return "";
  const time = fmt(e.starts_at, { hour: "numeric", minute: "2-digit" });
  const gap = daysBetween(today, dayOf(e.starts_at));
  return gap <= 0 ? `Today · ${time}` : gap === 1 ? `Tomorrow · ${time}` : time;
}

// ticket colors by the body's palette index (lib/jurisdiction.BODY_PALETTE),
// from the tint pairs in lib/tokens.json
const TICKET: { bg: string; text: string; rule: string }[] = [
  { bg: "bg-tint-sage", text: "text-tint-sage-text", rule: "border-tint-sage-text/30" },
  { bg: "bg-tint-ochre", text: "text-tint-ochre-text", rule: "border-tint-ochre-text/30" },
  { bg: "bg-tint-plum", text: "text-tint-plum-text", rule: "border-tint-plum-text/30" },
  { bg: "bg-tint-sage", text: "text-tint-sage-text", rule: "border-tint-sage-text/30" },
  { bg: "bg-callout", text: "text-tint-ochre-text", rule: "border-tint-ochre-text/30" },
];
const ticketOf = (body: string | null) => {
  const i = bodyColor(body);
  return i === null ? { bg: "bg-card", text: "text-ink", rule: "border-hairline" } : TICKET[i % TICKET.length];
};

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

const meetingHref = (e: UpcomingEvent) => `/meetings/upcoming/${encodeURIComponent(e.event_id)}`;


/** The agenda on one line: hearings first, then the rest, then how many more. */
function Topics({ entry }: { entry: DocketEntry }) {
  const topics = [...entry.hearings, ...entry.rest];
  const shown = topics.slice(0, 3);
  const more = topics.length - shown.length;
  if (shown.length === 0) {
    return (
      <p className="truncate text-[13px] text-muted">
        {entry.detail && !entry.detail.has_agenda_text ? "Agenda not posted yet" : "Nothing tracked on this agenda"}
      </p>
    );
  }
  return (
    <p className="flex min-w-0 items-baseline gap-x-1.5 text-[13px] leading-snug text-body">
      <span className="min-w-0 truncate">
        {shown.map((t: UpcomingAgendaTopic, i) => (
          <span key={t.slug}>
            {i > 0 && <span aria-hidden="true"> · </span>}
            <Link
              href={`/topics/${t.slug}`}
              className={`underline-offset-2 hover:text-ink hover:underline ${t.hearing ? "font-semibold text-tint-rust-text" : ""}`}
              title={[t.case, t.hearing ? "Public hearing" : t.current_status ? cap(t.current_status.replace(/_/g, " ")) : null].filter(Boolean).join(" · ") || undefined}
            >
              {t.name}
              {t.hearing && <span className="sr-only"> (public hearing)</span>}
            </Link>
          </span>
        ))}
      </span>
      {more > 0 && (
        <Link href={meetingHref(entry.event)} className="shrink-0 text-[12px] font-semibold text-muted underline underline-offset-2 hover:text-ink">
          +{more} more
        </Link>
      )}
    </p>
  );
}

export default function HomeBand({ docket, today }: { docket: DocketEntry[]; today: string }) {
  return (
    <div className="grid items-center gap-x-6 gap-y-2 border-b border-hairline bg-canvas px-4 py-2.5 sm:px-6 lg:grid-cols-[minmax(0,1fr)_minmax(300px,400px)]">
      <section aria-label="Next on the agendas" className="flex min-w-0 items-center gap-3">
        <div className="hidden shrink-0 flex-col gap-0.5 xl:flex">
          <h2 className="text-[11px] font-semibold uppercase leading-tight tracking-[0.08em] text-muted">
            Next on
            <br />
            the agendas
          </h2>
          <Link href="/meetings" className="text-[12px] font-semibold text-muted underline underline-offset-2 hover:text-ink">
            All meetings
          </Link>
        </div>
        {docket.length === 0 ? (
          <p className="text-[14px] text-body">
            No upcoming meetings of the tracked bodies have been posted yet.{" "}
            <Link href="/meetings" className="font-semibold underline underline-offset-2">All meetings</Link>
          </p>
        ) : (
          // one row at every width: it scrolls sideways on a phone
          <ul className="-mx-4 flex min-w-0 flex-1 snap-x gap-2 overflow-x-auto px-4 [scrollbar-width:none] sm:mx-0 sm:px-0 [&::-webkit-scrollbar]:hidden">
            {docket.map((entry) => {
              const e = entry.event;
              const t = ticketOf(e.body);
              const name = e.body ? bodyLabel(e.body) : e.title;
              // a meeting under way whose listing carries no time is today's
              const when = e.starts_at ?? (e.in_progress ? `${today}T00:00:00` : null);
              // relative: the strip's sr-only labels are absolutely placed;
              // without it they hang off the page and phones scroll sideways
              return (
                <li key={e.event_id} className="relative flex w-[82%] min-w-0 shrink-0 snap-start overflow-hidden rounded-lg border border-hairline bg-white sm:w-auto sm:flex-1 sm:shrink">
                  <Link
                    href={meetingHref(e)}
                    aria-label={`${name}${when ? `, ${fmt(when, { weekday: "long", month: "long", day: "numeric" })}` : ""}`}
                    className={`flex w-[50px] shrink-0 flex-col items-center justify-center py-1.5 text-center ${t.bg} ${t.text}`}
                  >
                    {when ? (
                      <>
                        <span className="text-[10px] font-semibold uppercase leading-none tracking-[0.08em]">{fmt(when, { weekday: "short" })}</span>
                        <span className="font-display text-[21px] font-medium leading-[1.05]">{fmt(when, { day: "numeric" })}</span>
                        <span className="text-[10px] font-semibold uppercase leading-none tracking-[0.08em]">{fmt(when, { month: "short" })}</span>
                      </>
                    ) : (
                      <span className="text-[11px] font-semibold">TBA</span>
                    )}
                  </Link>
                  <div className="flex min-w-0 flex-1 flex-col justify-center gap-0.5 px-3 py-1.5">
                    <div className="flex min-w-0 items-baseline justify-between gap-x-2">
                      <Link href={meetingHref(e)} className="min-w-0 truncate text-[13px] font-bold text-ink underline-offset-2 hover:underline">
                        {name}
                      </Link>
                      <span className={`shrink-0 text-[12px] font-semibold ${e.in_progress ? "text-tint-rust-text" : "text-muted"}`}>{timeLine(e, today)}</span>
                    </div>
                    <Topics entry={entry} />
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {/* phones reach Ask from the header menu; here it would push the map down */}
      <section aria-labelledby="ask-home" className="hidden min-w-0 lg:block">
        <h2 id="ask-home" className="sr-only">
          Ask the hound
        </h2>
        <form
          action="/ask"
          method="get"
          className="flex h-11 items-center gap-2 rounded-full border border-forest bg-white pl-3 pr-1 focus-within:shadow-[0_0_0_3px_rgba(38,61,50,0.15)]"
        >
          <Image src="/brand/hound.png" alt="" width={34} height={30} className="h-6 w-auto shrink-0" />
          <input
            name="q"
            required
            list="ask-home-ideas"
            aria-label={`Ask the hound a question about the ${jurisdiction()?.identity.noun ?? "city"}`}
            placeholder={`Ask what the ${cap(jurisdiction()?.identity.noun ?? "city")} decided…`}
            className="min-w-0 flex-1 bg-transparent text-[15px] text-ink outline-none placeholder:text-muted-soft"
          />
          <datalist id="ask-home-ideas">
            {askSuggestions().map((q) => (
              <option key={q} value={q} />
            ))}
          </datalist>
          <button className="h-9 shrink-0 rounded-full bg-forest px-4 text-sm font-semibold text-canvas hover:bg-forest-deep">
            Ask
          </button>
        </form>
      </section>
    </div>
  );
}
