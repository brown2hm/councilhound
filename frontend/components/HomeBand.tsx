import Image from "next/image";
import Link from "next/link";
import { bodyDot } from "@/components/BodyTag";
import StatusBadge from "@/components/StatusBadge";
import { BODY_LABELS, type UpcomingEvent } from "@/lib/api";
import { ASK_SUGGESTIONS, dayOf, daysBetween, type DocketEntry } from "@/lib/docket";
import { StripCards, StripEditorial, StripTickets } from "@/components/HomeStripOptions";

// The band above the map: what's on the next agendas, and the question box.
// Compact by design; the map stays the page.

// starts_at is the City's wall-clock time with no zone ("2026-12-14T19:00:00").
// Read and print it as UTC so it comes out unchanged on any server; converting
// it to Eastern on a UTC box would shift 7 PM to 2 PM.
export const wallClock = (iso: string) => new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + "Z");

export function when(e: UpcomingEvent, today: string): string {
  if (e.in_progress) return "Live now";
  if (!e.starts_at) return "";
  const gap = daysBetween(today, dayOf(e.starts_at));
  const day =
    gap <= 0
      ? "Today"
      : gap === 1
        ? "Tomorrow"
        : wallClock(e.starts_at).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" });
  const time = wallClock(e.starts_at).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", timeZone: "UTC" });
  return `${day} · ${time}`;
}

export type StripVariant = "current" | "a" | "b" | "c";

export default function HomeBand({
  docket,
  today,
  variant = "current",
}: {
  docket: DocketEntry[];
  today: string;
  variant?: StripVariant;
}) {
  if (variant === "a") return <StripCards docket={docket} today={today} />;
  if (variant === "b") return <StripTickets docket={docket} today={today} />;
  if (variant === "c") return <StripEditorial docket={docket} today={today} />;
  return <CurrentBand docket={docket} today={today} />;
}

function CurrentBand({ docket, today }: { docket: DocketEntry[]; today: string }) {
  return (
    <div className="grid gap-x-8 gap-y-4 border-b border-hairline bg-canvas px-4 py-4 sm:px-6 lg:grid-cols-[minmax(0,1fr)_420px] lg:py-3.5">
      <section aria-labelledby="coming-up" className="min-w-0">
        <div className="mb-1.5 flex items-baseline justify-between gap-3">
          <h2 id="coming-up" className="text-[12px] font-semibold uppercase tracking-[0.08em] text-muted">
            Coming up on the agendas
          </h2>
          <Link href="/meetings" className="text-[12px] font-semibold text-muted underline underline-offset-2 hover:text-ink">
            All meetings
          </Link>
        </div>
        {docket.length === 0 ? (
          <p className="text-[14px] text-body">No council or commission meetings in the next three weeks.</p>
        ) : (
          <ul className="grid gap-x-6 gap-y-2.5 md:grid-cols-3">
            {docket.map(({ event: e, hearings, rest, detail }) => {
              const topics = [...hearings, ...rest];
              const shown = topics.slice(0, 3);
              const more = topics.length - shown.length;
              const href = `/meetings/upcoming/${encodeURIComponent(e.event_id)}`;
              return (
                <li key={e.event_id} className="min-w-0 text-[13px] leading-snug">
                  <Link href={href} className="flex items-center gap-1.5 font-semibold text-ink underline-offset-2 hover:underline">
                    {e.body && <span aria-hidden className={`h-2 w-2 shrink-0 rounded-full ${bodyDot(e.body)}`} />}
                    <span className="truncate">{e.body ? BODY_LABELS[e.body] ?? e.body : e.title}</span>
                  </Link>
                  <div className={`text-[12px] ${e.in_progress ? "font-semibold text-tint-rust-text" : "text-muted"}`}>
                    {when(e, today)}
                  </div>
                  {shown.length > 0 ? (
                    <ul className="mt-1">
                      {shown.map((t) => (
                        <li key={t.slug} className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 py-[2px]">
                          <Link
                            href={`/topics/${t.slug}`}
                            className={`min-w-0 text-body underline-offset-2 hover:text-ink hover:underline ${t.hearing ? "font-semibold" : ""}`}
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
                          <Link href={href} className="text-[12px] font-semibold text-muted underline underline-offset-2 hover:text-ink">
                            and {more} more
                          </Link>
                        </li>
                      )}
                    </ul>
                  ) : (
                    <p className="mt-1 text-muted">
                      {detail && !detail.has_agenda_text ? "Agenda not posted yet" : "Nothing tracked on this agenda"}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <section aria-labelledby="ask-home" className="min-w-0">
        <div className="mb-1.5 flex items-center gap-2">
          <Image src="/brand/hound.png" alt="" width={34} height={30} className="h-4 w-auto" />
          <h2 id="ask-home" className="text-[12px] font-semibold uppercase tracking-[0.08em] text-muted">
            Ask the hound
          </h2>
        </div>
        <form action="/ask" method="get" className="flex items-center gap-2 rounded-lg border border-hairline bg-white p-1.5 pl-3.5 focus-within:border-forest">
          <input
            name="q"
            required
            aria-label="Your question about the city"
            placeholder="What has the council decided about affordable housing?"
            className="min-w-0 flex-1 bg-transparent py-1.5 text-[15px] text-ink outline-none placeholder:text-muted-soft"
          />
          <button className="min-h-[40px] shrink-0 rounded-md bg-forest px-4 text-sm font-semibold text-canvas hover:bg-forest-deep">
            Ask
          </button>
        </form>
        <p className="mt-1.5 text-[12px] leading-snug text-muted">
          Reads votes, transcripts, project records and member histories, and cites every answer.{" "}
          <Link
            href={`/ask?q=${encodeURIComponent(ASK_SUGGESTIONS[0])}`}
            className="hidden font-semibold underline underline-offset-2 hover:text-ink sm:inline"
          >
            Try one
          </Link>
        </p>
      </section>
    </div>
  );
}
