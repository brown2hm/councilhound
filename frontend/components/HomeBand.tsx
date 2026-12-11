import Image from "next/image";
import Link from "next/link";
import StatusBadge from "@/components/StatusBadge";
import { type UpcomingAgendaTopic, type UpcomingEvent } from "@/lib/api";
import { askSuggestionLabels, askSuggestions, dayOf, daysBetween, type DocketEntry } from "@/lib/docket";
import { bodyColor, bodyLabel, jurisdiction } from "@/lib/jurisdiction";

// The band above the map: the next agendas as tickets tinted by body, and the
// question box as a search bar. Two different shapes on purpose, so the
// meetings and the Ask box never read as one strip. The map stays the page.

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


function Topics({ entry }: { entry: DocketEntry }) {
  const topics = [...entry.hearings, ...entry.rest];
  const shown = topics.slice(0, 3);
  const more = topics.length - shown.length;
  if (shown.length === 0) {
    return (
      <p className="mt-1 text-[13px] text-body">
        {entry.detail && !entry.detail.has_agenda_text ? "Agenda not posted yet" : "Nothing tracked on this agenda"}
      </p>
    );
  }
  return (
    <ul className="mt-1 text-[13px] leading-snug">
      {shown.map((t: UpcomingAgendaTopic) => (
        <li key={t.slug} className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 py-[2px]">
          <Link
            href={`/topics/${t.slug}`}
            className={`min-w-0 text-body-strong underline-offset-2 hover:text-ink hover:underline ${t.hearing ? "font-semibold" : ""}`}
          >
            {t.name}
          </Link>
          {t.hearing ? (
            <span className="shrink-0 rounded-full bg-tint-rust px-1.5 py-px text-[10px] font-semibold uppercase tracking-[0.5px] text-tint-rust-text">
              hearing
            </span>
          ) : (
            t.current_status && <StatusBadge status={t.current_status} variant="outline" />
          )}
        </li>
      ))}
      {more > 0 && (
        <li className="py-[2px]">
          <Link href={meetingHref(entry.event)} className="text-[12px] font-semibold underline underline-offset-2 hover:text-ink">
            and {more} more
          </Link>
        </li>
      )}
    </ul>
  );
}

export default function HomeBand({ docket, today }: { docket: DocketEntry[]; today: string }) {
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
          <p className="text-[14px] text-body">No public meetings of the tracked bodies in the next three weeks.</p>
        ) : (
          // stacked on phones so every meeting shows; a row from md up
          <ul className="grid gap-2 md:flex md:gap-2.5">
            {docket.map((entry) => {
              const e = entry.event;
              const t = ticketOf(e.body);
              const name = e.body ? bodyLabel(e.body) : e.title;
              return (
                <li key={e.event_id} className={`flex min-w-0 rounded-lg md:flex-1 ${t.bg} ${t.text}`}>
                  <Link
                    href={meetingHref(e)}
                    aria-label={`${name}${e.starts_at ? `, ${fmt(e.starts_at, { weekday: "long", month: "long", day: "numeric" })}` : ""}`}
                    className={`flex w-[58px] shrink-0 flex-col items-center justify-center border-r-2 border-dashed ${t.rule} py-2 text-center`}
                  >
                    {e.starts_at ? (
                      <>
                        <span className="text-[10px] font-semibold uppercase tracking-[0.08em]">{fmt(e.starts_at, { weekday: "short" })}</span>
                        <span className="font-display text-[24px] font-medium leading-none">{fmt(e.starts_at, { day: "numeric" })}</span>
                        <span className="text-[10px] font-semibold uppercase tracking-[0.08em]">{fmt(e.starts_at, { month: "short" })}</span>
                      </>
                    ) : (
                      <span className="text-[11px] font-semibold">TBA</span>
                    )}
                  </Link>
                  <div className="min-w-0 flex-1 px-3 py-2">
                    <div className="flex flex-wrap items-baseline justify-between gap-x-2">
                      <Link href={meetingHref(e)} className="text-[13px] font-bold underline-offset-2 hover:underline">
                        {name}
                      </Link>
                      <span className={`text-[12px] font-semibold ${e.in_progress ? "text-tint-rust-text" : ""}`}>{timeLine(e, today)}</span>
                    </div>
                    <Topics entry={entry} />
                  </div>
                </li>
              );
            })}
          </ul>
        )}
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
            aria-label={`Ask the hound a question about the ${jurisdiction()?.identity.noun ?? "city"}`}
            placeholder={`Ask the hound about anything the ${cap(jurisdiction()?.identity.noun ?? "city")} decided…`}
            className="min-w-0 flex-1 bg-transparent text-[16px] text-ink outline-none placeholder:text-muted-soft"
          />
          <button className="h-10 shrink-0 rounded-full bg-forest px-5 text-sm font-semibold text-canvas hover:bg-forest-deep">
            Ask
          </button>
        </form>
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          <span className="text-[12px] text-muted">Try:</span>
          {askSuggestionLabels().map((label, i) => (
            <Link
              key={label}
              href={`/ask?q=${encodeURIComponent(askSuggestions()[i])}`}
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
