import Image from "next/image";
import Link from "next/link";
import BodyTag, { bodyDot } from "@/components/BodyTag";
import FollowButton from "@/components/FollowButton";
import StatusBadge from "@/components/StatusBadge";
import {
  api,
  formatDate,
  PUBLIC_API_URL,
  type ChangesResponse,
  type DissentQuote,
  type EntityChange,
  type HotTopic,
  type HotTopicsResponse,
  type MeetingDetail,
  type UpcomingEvent,
  type VoteInfo,
} from "@/lib/api";
import { voteShape } from "@/lib/briefing";
import { dissentLabel, motionOutcome } from "@/lib/motions";
import { askSuggestions, dayOf, daysBetween, docketEntry, localDay, type DocketEntry } from "@/lib/docket";
import { bodyLabel, bodyRecommends, getJurisdiction, hasElection, hotBodies, jurisdiction, legislativeBody } from "@/lib/jurisdiction";
import { electionAhead, electionInNews } from "@/lib/election";
import { stripMarkers } from "@/lib/markers";

export const dynamic = "force-dynamic";

export async function generateMetadata() {
  const j = await getJurisdiction();
  return {
    title: "Briefing",
    description: `The week in ${j.identity.short_name} government: decisions, contested votes and what's next.`,
  };
}

const noun = () => jurisdiction()?.identity.noun ?? "city";

// The briefing is a front page, not a dashboard: one lede, then ruled
// ledgers. Every row carries a noun and a reason.

interface Decision {
  badge: string; // PASSED | FAILED | DENIED | CONTINUED | RECOMMENDED
  tally: string; // "unanimous" | "4–2" | "5–0–1" | "" when the record has no count
  split: boolean; // at least one no vote
  dissent: string[]; // last names recorded as voting no
  tint: string;
  body: string;
  date: string;
  title: string;
  text: string;
  meetingId: number;
  label: string | null; // the agenda item's label, to tie status moves to their vote
  otherTallies: string[]; // the item's other motions, when it took more than one vote
  tieBroken?: boolean; // members split evenly; it carried on the presiding officer's vote
  said?: DissentQuote | null; // a dissenter's own sentence, with the moment it was said
  watchUrl?: string | null; // where the item starts in the recording
  project?: string | null; // the official project the item is filed under, when there is one
}

const TINTS: Record<string, string> = {
  approved: "bg-tint-sage text-tint-sage-text",
  split: "bg-tint-ochre text-tint-ochre-text",
  denied: "bg-tint-rust text-tint-rust-text",
  proposed: "bg-tint-plum text-tint-plum-text",
  deferred: "bg-strong text-body",
};

function deriveDecisions(details: MeetingDetail[]): Decision[] {
  const decisions: Decision[] = [];
  for (const m of details) {
    for (const item of m.agenda_items) {
      if (!item.title) continue;
      // procedural housekeeping doesn't belong on the front page
      if (/\b(minutes|remote participation|adoption of (the )?agenda|adjourn)\b/i.test(item.title)) {
        continue;
      }
      // an item can take several motions; the closest one is the news
      const noes = (v: VoteInfo) => Object.values(v.vote_breakdown ?? {}).filter((c) => c === "no").length;
      const vote = item.votes.reduce<VoteInfo | undefined>((best, v) => (!best || noes(v) > noes(best) ? v : best), undefined);
      const text = item.outcome ?? vote?.description ?? "";
      if (vote) {
        const shape = voteShape(vote, item.outcome);
        // the item's decision, not the closest motion's result: a carried
        // motion to deny is a denial, a failed amendment leaves it approved
        const outcome = item.decision?.outcome ?? motionOutcome(vote);
        const badge =
          outcome === "denied" ? "DENIED" : outcome === "approved" ? "PASSED" : outcome === "failed" ? "FAILED" : "CONTINUED";
        const tint =
          outcome === "approved"
            ? shape.split
              ? TINTS.split
              : TINTS.approved
            : outcome === "failed" || outcome === "denied"
              ? TINTS.denied
              : TINTS.deferred;
        const dissent = Object.entries(vote.vote_breakdown ?? {})
          .filter(([, cast]) => cast === "no")
          .map(([name]) => name);
        decisions.push({
          badge,
          tally: shape.tally,
          split: shape.split,
          dissent,
          tint,
          body: m.body,
          date: m.date,
          title: item.title,
          text,
          meetingId: m.id,
          label: item.label ?? null,
          otherTallies: item.votes
            .filter((v) => v !== vote)
            .map((v) => voteShape(v, null).tally)
            .filter(Boolean),
          tieBroken: shape.tieBroken,
          said: item.dissent_quote ?? null,
          watchUrl: item.watch_url,
          project: item.entities.find((e) => e.official_slug && e.entity_type !== "case_number")?.name ?? null,
        });
      } else if (item.outcome && /recommend/i.test(item.outcome) && bodyRecommends(m.body)) {
        decisions.push({
          badge: "RECOMMENDED",
          tally: "",
          split: false,
          dissent: [],
          tint: TINTS.proposed,
          body: m.body,
          date: m.date,
          title: item.title,
          text: item.outcome,
          meetingId: m.id,
          label: item.label ?? null,
          otherTallies: [],
        });
      }
    }
  }
  return decisions;
}

const isConsent = (d: Decision) => /^consent agenda/i.test(d.title);

const WORDS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"];
const word = (n: number) => WORDS[n] ?? String(n);
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const plural = (n: number, noun: string) => `${word(n)} ${noun}${n === 1 ? "" : "s"}`;
/** Clip at a word, never mid-word ("two upper-story reside…"). */
const clip = (text: string, n: number) => {
  if (text.length <= n) return text;
  let cut = text.slice(0, n);
  const space = cut.lastIndexOf(" ");
  if (space > n * 0.6) cut = cut.slice(0, space);
  return cut.replace(/[\s,;:(–-]+$/, "") + "…";
};
/** An outcome worth quoting says something; "Done per annotated agenda." is
 * the County clerk's shorthand for "this happened", not news. */
const quotable = (text: string | null | undefined): text is string =>
  !!text && text.replace(/\b(done|approved|adopted)?\s*per (the )?annotated agenda\.?/gi, "").trim().length >= 25;

/** The agenda excerpt is a fixed window around the name: it opens mid-word
 * and runs on into "Staff Report Presentation 9. Second public comment…".
 * Trim to the sentence that names the item. */
function agendaWords(context: string, name: string): string {
  let text = context;
  if (text.startsWith("…")) text = "…" + text.slice(1).replace(/^\S*\s+/, "");
  const at = text.toLowerCase().indexOf(name.toLowerCase());
  const tail = at >= 0 ? text.slice(at + name.length) : text;
  const stop = tail.search(/\s(staff report|presentation\b|motion\b)|\s\d{1,2}\.\s+[A-Z(]|\.\s+[A-Z]/);
  if (stop >= 0) text = text.slice(0, (at >= 0 ? at + name.length : 0) + stop) + (/[.!?]$/.test(tail.slice(0, stop)) ? "" : ".");
  return clip(text, 240);
}
// update texts open with the agenda label the extractor saw: "[7b] Carports were…"
const unlabel = stripMarkers;

/** "five measures passed, all unanimous, and one failed" — lowercase, no period. */
function voteSentence(decisions: Decision[]): string {
  const passed = decisions.filter((d) => d.badge === "PASSED");
  const failed = decisions.filter((d) => d.badge === "FAILED").length;
  const denied = decisions.filter((d) => d.badge === "DENIED").length;
  const other = decisions.length - passed.length - failed - denied;
  const parts: string[] = [];
  if (passed.length) parts.push(`${plural(passed.length, "measure")} passed`);
  if (denied) parts.push(`${word(denied)} denied`);
  if (failed) parts.push(`${word(failed)} failed`);
  if (other) parts.push(`${word(other)} still in motion`);
  if (!parts.length) return "";
  let s = parts.length > 1 ? parts.slice(0, -1).join(", ") + ", and " + parts.at(-1) : parts[0];
  const voted = decisions.filter((d) => d.badge === "PASSED" || d.badge === "FAILED" || d.badge === "DENIED");
  const split = voted.filter((d) => d.split).length;
  const known = voted.filter((d) => d.tally).length;
  if (split) s += split === 1 ? ", one on a split vote" : `, ${word(split)} on split votes`;
  else if (known === voted.length && voted.length > 1) s += ", all unanimous";
  else if (known === voted.length && voted.length === 1) s += ", unanimously";
  return s;
}

function countHeadline(decisions: Decision[], changes: ChangesResponse): string {
  const moved = changes.changes.filter((c) => c.kind === "status_change").length;
  const fresh = changes.changes.length - moved;
  const sentences: string[] = [];
  const votes = voteSentence(decisions);
  if (votes) sentences.push(cap(votes) + ".");
  if (moved) sentences.push(cap(plural(moved, "topic")) + " changed status.");
  if (!sentences.length && fresh) sentences.push(cap(plural(fresh, "topic")) + " new to the record.");
  return sentences.length ? sentences.join(" ") : "The latest from city hall.";
}

const meetingNames = (details: MeetingDetail[]) =>
  details.map((m) => `the ${bodyLabel(m.body)} meeting on ${formatDate(m.date)}`).join(" and ");

const fmtTime = (iso: string) => new Date(iso).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
const fmtWeekday = (iso: string) => new Date(iso).toLocaleDateString("en-US", { weekday: "long" });
const fmtShort = (iso: string) =>
  new Date(iso.length === 10 ? iso + "T00:00:00" : iso).toLocaleDateString("en-US", { month: "short", day: "numeric" });

/** "today", "tomorrow", "Monday", or "Mon, Sep 22" once it's more than a week out. */
function relativeDay(iso: string, today: string): string {
  const gap = daysBetween(today, dayOf(iso));
  if (gap <= 0) return "today";
  if (gap === 1) return "tomorrow";
  if (gap < 7) return fmtWeekday(iso);
  return new Date(iso).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
}

// ---------------------------------------------------------------------------
// The docket: upcoming meetings with what's on them

// docket helpers (topics worth showing, hearings first) live in lib/docket.ts

// ---------------------------------------------------------------------------
// The lede

interface Lede {
  eyebrow: string;
  headline: React.ReactNode;
  quote?: string; // the agenda's own words
  said?: { text: string; speaker: string; slug: string | null; href: string | null; at: string }; // a member's own words
  meta: React.ReactNode;
}

function hearingLede(entry: DocketEntry, today: string): Lede {
  const e = entry.event;
  const lead = entry.hearings[0];
  const others = entry.hearings.slice(1, 4);
  const who = e.body ? bodyLabel(e.body) : e.title;
  const when = e.starts_at ? `${relativeDay(e.starts_at, today)} at ${fmtTime(e.starts_at)}` : "soon";
  return {
    eyebrow: `Public hearing · ${who} · ${e.starts_at ? `${fmtShort(e.starts_at)}, ${fmtTime(e.starts_at)}` : ""}`,
    headline: (
      <>
        {who} holds a public hearing {when} on{" "}
        <Link href={`/topics/${lead.slug}`} className="underline decoration-sage/50 decoration-2 underline-offset-[6px] hover:decoration-forest">
          {lead.name}
        </Link>
        .
      </>
    ),
    quote: lead.agenda_context ? agendaWords(lead.agenda_context, lead.name) : undefined,
    meta: (
      <>
        {others.length > 0 && (
          <>
            Also at the hearing:{" "}
            {others.map((t, i) => (
              <span key={t.slug}>
                {i > 0 && ", "}
                <Link href={`/topics/${t.slug}`} className="underline underline-offset-2 hover:text-ink">
                  {t.name}
                </Link>
              </span>
            ))}
            {". "}
          </>
        )}
        {lead.update_count > 0 && (
          <>
            {lead.update_count} prior discussion{lead.update_count === 1 ? "" : "s"} on the record.{" "}
          </>
        )}
        {lead.evaluation_slug && (
          <>
            <Link href={`/development/${lead.evaluation_slug}/analysis`} className="underline underline-offset-2 hover:text-ink">
              impact analysis
            </Link>
            {" · "}
          </>
        )}
        <Link href={`/meetings/upcoming/${encodeURIComponent(e.event_id)}`} className="underline underline-offset-2 hover:text-ink">
          the pre-meeting brief
        </Link>
        {e.agenda_url && (
          <>
            {" · "}
            <a href={e.agenda_url} target="_blank" className="underline underline-offset-2 hover:text-ink">
              agenda
            </a>
          </>
        )}
      </>
    ),
  };
}

// "Public hearing and Council action on proposed amendments to X" is the
// agenda's phrasing; the news is the amendments to X.
const plainTitle = (title: string) =>
  title
    .replace(/^(public hearing|council action|consideration|discussion)( and (council )?(action|consideration))?( on| of)? (the )?(proposed )?/i, "")
    // the County files "Board Adoption of the 2027 Legislative Program"
    .replace(/^(board|council) (adoption|approval|endorsement|authorization) of /i, "")
    // lowercase a leading common word, not an acronym or a name ("ADU", "Tysons")
    .replace(/^([A-Z])([a-z]+)\b/, (w, first: string, rest: string) =>
      /^(a|an|the|amendments?|adoption|approval|appropriation|authorization|request|resolution|ordinance|proposed|consideration)$/i.test(w)
        ? first.toLowerCase() + rest
        : w);

const clock = (seconds: number) => {
  const s = Math.floor(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}` : `${m}:${String(s % 60).padStart(2, "0")}`;
};

function contestedLede(d: Decision): Lede {
  const who = bodyLabel(d.body);
  // the project the item is filed under says what it is better than the
  // agenda's sentence about it
  const headlineTitle = d.project ?? clip(plainTitle(d.title), 120);
  const verb =
    d.badge === "FAILED" ? "rejected" : d.badge === "DENIED" ? `denied${d.tally ? `, ${d.tally},` : ""}` : `split ${d.tally || ""} on`.replace("  ", " ");
  const others = d.otherTallies.length
    ? ` ${d.otherTallies.length === 1 ? "A second motion on the item went" : "Other motions on the item went"} ${d.otherTallies.join(", ")}.`
    : "";
  return {
    eyebrow: `${d.badge === "FAILED" ? "Failed vote" : d.badge === "DENIED" ? "Denied" : "Split vote"} · ${who} · ${fmtShort(d.date)}`,
    headline: (
      <>
        {who} {verb}{" "}
        <Link href={`/meetings/${d.meetingId}`} className="underline decoration-sage/50 decoration-2 underline-offset-[6px] hover:decoration-forest">
          {headlineTitle}
        </Link>
        {headlineTitle.endsWith("…") ? "" : "."}
      </>
    ),
    // the dissenter's own words lead when the transcript has them
    said: d.said
      ? { text: d.said.text, speaker: d.said.speaker, slug: d.said.slug, href: d.said.watch_url, at: clock(d.said.start_seconds) }
      : undefined,
    quote: !d.said && quotable(d.text) ? clip(d.text, 220) : undefined,
    meta: (
      <>
        {d.dissent.length > 0 && <>{dissentLabel(d.badge === "DENIED" ? "denied" : null)}: {d.dissent.join(", ")}.</>}
        {d.tieBroken && (d.body === legislativeBody()?.key && legislativeBody()?.roles.includes("Mayor") ? " The Mayor broke the tie." : " It carried on a tie-breaking vote.")}
        {others}{" "}
        {!d.said && d.watchUrl && (
          <>
            <a href={d.watchUrl} className="underline underline-offset-2 hover:text-ink">
              watch the item
            </a>
            {" · "}
          </>
        )}
        <Link href={`/meetings/${d.meetingId}`} className="underline underline-offset-2 hover:text-ink">
          the full meeting
        </Link>
      </>
    ),
  };
}

function meetingLede(entry: DocketEntry, today: string): Lede {
  const e = entry.event;
  const who = e.body ? bodyLabel(e.body) : e.title;
  const top = entry.rest.slice(0, 3);
  return {
    eyebrow: `Next meeting · ${who} · ${e.starts_at ? `${fmtShort(e.starts_at)}, ${fmtTime(e.starts_at)}` : ""}`,
    headline: (
      <>
        {who} meets {e.starts_at ? relativeDay(e.starts_at, today) : "soon"}
        {e.starts_at ? ` at ${fmtTime(e.starts_at)}` : ""}
        {top.length > 0 && (
          <>
            {" "}
            with{" "}
            {top.map((t, i) => (
              <span key={t.slug}>
                {i > 0 && (i === top.length - 1 ? " and " : ", ")}
                <Link href={`/topics/${t.slug}`} className="underline decoration-sage/50 decoration-2 underline-offset-[6px] hover:decoration-forest">
                  {t.name}
                </Link>
              </span>
            ))}{" "}
            on the agenda
          </>
        )}
        .
      </>
    ),
    meta: (
      <>
        <Link href={`/meetings/upcoming/${encodeURIComponent(e.event_id)}`} className="underline underline-offset-2 hover:text-ink">
          the pre-meeting brief
        </Link>
        {e.agenda_url && (
          <>
            {" · "}
            <a href={e.agenda_url} target="_blank" className="underline underline-offset-2 hover:text-ink">
              agenda
            </a>
          </>
        )}
      </>
    ),
  };
}

function countLede(decisions: Decision[], changes: ChangesResponse, details: MeetingDetail[], stale: boolean): Lede {
  const named = meetingNames(details);
  return {
    eyebrow: stale ? `The last meeting · ${details[0] ? fmtShort(details[0].date) : ""}` : `The last ${changes.days} days`,
    headline: countHeadline(decisions, changes),
    meta: details.length
      ? stale
        ? `No meetings in the last ${changes.days} days. The record below is from ${named}.`
        : `From ${named}.`
      : "",
  };
}

// ---------------------------------------------------------------------------
// Pieces

function Masthead({ latest }: { latest: string }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-x-6 gap-y-3 border-b-2 border-ink pb-3">
      <div>
        <div className="font-display text-[30px] font-medium leading-none tracking-[-0.4px] text-ink sm:text-[34px]">The Briefing</div>
        <div className="mt-1.5 text-[12px] font-semibold uppercase tracking-[1.2px] text-muted">
          {jurisdiction()?.identity.short_name}, {jurisdiction()?.identity.state_abbr} · Record through {latest}
        </div>
      </div>
      <div className="flex items-center justify-end gap-3">
        <FollowButton target={{ kind: "briefing" }} label="Get this weekly" size="sm" />
      </div>
    </div>
  );
}


function AskBand({ election }: { election: boolean }) {
  return (
    <section aria-labelledby="ask-band" className="border-y border-hairline bg-soft px-4 py-5 sm:px-6">
      <div className="flex flex-col gap-4 md:flex-row md:items-center md:gap-8">
        <div className="md:w-[300px] md:shrink-0">
          <div className="mb-1.5 flex items-center gap-2">
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-hairline bg-canvas">
              <Image src="/brand/hound.png" alt="" width={34} height={30} className="h-5 w-auto" />
            </span>
            <span className="text-[11px] font-semibold uppercase tracking-[1.2px] text-muted">Ask the hound</span>
          </div>
          <h2 id="ask-band" className="font-display text-[22px] font-medium leading-tight tracking-[-0.2px] text-ink">
            Ask the hound anything about the {noun()}.
          </h2>
          <p className="mt-1.5 text-[13px] leading-snug text-muted">
            It reads votes, transcripts, the project wiki{hasElection() ? ", member records and election dates" : " and member records"}, and cites every answer.
          </p>
        </div>
        <div className="min-w-0 flex-1">
          <form action="/ask" method="get" className="flex items-center gap-2 rounded-lg border border-hairline bg-canvas p-1.5 pl-3.5 focus-within:border-forest">
            <input
              name="q"
              required
              aria-label="Your question"
              placeholder={jurisdiction()?.display.ask_placeholder || "What has the council decided about affordable housing?"}
              className="min-w-0 flex-1 bg-transparent py-1.5 text-[15px] text-ink outline-none placeholder:text-muted-soft"
            />
            <button className="shrink-0 rounded-md bg-forest px-4 py-2 text-sm font-semibold text-canvas hover:bg-forest-deep">
              Ask
            </button>
          </form>
          <div className="mt-2.5 flex flex-wrap gap-2">
            {election && (
              <Link
                href="/election"
                className="rounded-full bg-forest px-3 py-1 text-[12px] font-semibold leading-snug text-canvas hover:bg-forest-deep"
              >
                Compare every candidate on the November 3 ballot →
              </Link>
            )}
            {askSuggestions().map((q) => (
              <Link
                key={q}
                href={`/ask?q=${encodeURIComponent(q)}`}
                className="rounded-full border border-hairline bg-canvas px-3 py-1 text-[12px] leading-snug text-body hover:border-forest hover:text-ink"
              >
                {q}
              </Link>
            ))}
          </div>
        </div>
      </div>
    </section>
  );
}

function ElectionBand({ ahead }: { ahead: boolean }) {
  return (
    <Link
      href="/election"
      className="group flex flex-col gap-1 border-b border-hairline py-3 sm:flex-row sm:items-baseline sm:justify-between"
    >
      <span className="font-display text-[18px] font-medium leading-snug text-ink group-hover:underline group-hover:decoration-hairline group-hover:underline-offset-4">
        {ahead
          ? "November 3 City election: every candidate, the same sources for each, answers side by side"
          : "November 3 City election results: who was elected Mayor, to Council and to the School Board"}
      </span>
      <span className="shrink-0 text-[13px] font-semibold text-hound">
        {ahead ? "Mayor · Council · School Board →" : "See the count →"}
      </span>
    </Link>
  );
}

function LedeBlock({ lede }: { lede: Lede }) {
  return (
    <section className="text-body">
      <div className="mb-2 text-[11px] font-semibold uppercase tracking-[1.5px] text-hound">{lede.eyebrow}</div>
      <h1 className="max-w-[880px] font-display text-[26px] font-medium leading-[1.15] tracking-[-0.3px] text-ink [text-wrap:balance] sm:text-[34px]">
        {lede.headline}
      </h1>
      {lede.said && (
        <figure className="mt-4 max-w-[720px] border-l-2 border-ochre pl-4">
          <blockquote className="font-display text-[18px] leading-snug text-ink">“{lede.said.text}”</blockquote>
          <figcaption className="mt-1.5 text-[13px] text-muted">
            {lede.said.slug ? (
              <Link href={`/members/${lede.said.slug}`} className="font-semibold text-body underline-offset-2 hover:underline">
                {lede.said.speaker}
              </Link>
            ) : (
              <span className="font-semibold text-body">{lede.said.speaker}</span>
            )}
            , who voted no
            {lede.said.href && (
              <>
                {" · "}
                <a href={lede.said.href} className="font-semibold text-body underline underline-offset-2 hover:text-ink">
                  ▶ Watch this moment ({lede.said.at})
                </a>
              </>
            )}
          </figcaption>
        </figure>
      )}
      {lede.quote && (
        <p className="mt-3 max-w-[720px] border-l-2 border-hairline pl-4 font-display text-[15px] italic leading-snug text-muted">
          {lede.quote}
        </p>
      )}
      {lede.meta && <p className="mt-3 max-w-[760px] text-[13px] leading-relaxed text-muted">{lede.meta}</p>}
    </section>
  );
}

function SectionHead({ title, aside }: { title: string; aside?: React.ReactNode }) {
  return (
    <div className="mb-2 flex flex-wrap items-baseline justify-between gap-3 border-b-2 border-ink pb-1.5">
      <h2 className="font-display text-[24px] font-medium leading-none tracking-[-0.2px]">{title}</h2>
      {aside && <span className="flex gap-3 text-[12px] font-semibold text-muted">{aside}</span>}
    </div>
  );
}

const hearingPill = (
  <span className="rounded-full bg-tint-rust px-2 py-[2px] text-[11px] font-semibold uppercase tracking-[0.5px] text-tint-rust-text">
    hearing
  </span>
);

function Docket({
  entries,
  advisory,
  today,
}: {
  entries: DocketEntry[];
  advisory: UpcomingEvent[];
  today: string;
}) {
  if (entries.length === 0 && advisory.length === 0) return null;
  const when = (e: UpcomingEvent) =>
    e.in_progress ? (
      <span className="font-semibold text-tint-rust-text">● Live now</span>
    ) : e.starts_at ? (
      <>
        {cap(relativeDay(e.starts_at, today))}
        <span className="text-muted"> · {fmtTime(e.starts_at)}</span>
      </>
    ) : null;
  return (
    <section>
      <SectionHead
        title="On the docket"
        aside={
          <>
            <Link href="/meetings" className="underline underline-offset-2 hover:text-ink">
              all upcoming
            </Link>
            <a href={`${PUBLIC_API_URL}/meetings/upcoming.ics`} className="underline underline-offset-2 hover:text-ink">
              calendar feed
            </a>
          </>
        }
      />
      <ul className="divide-y divide-hairline">
        {entries.map(({ event: e, hearings, rest, detail }) => {
          const shown = [...hearings, ...rest].slice(0, 5);
          const more = hearings.length + rest.length - shown.length;
          return (
            <li key={e.event_id} className="grid gap-x-5 gap-y-1 py-3 sm:grid-cols-[120px_1fr]">
              <div className="text-[13px] leading-snug">
                <div className="font-semibold">{when(e)}</div>
                <div className="mt-0.5 flex items-center gap-1.5 text-muted">
                  {e.body && <span aria-hidden className={`h-2 w-2 shrink-0 rounded-full ${bodyDot(e.body)}`} />}
                  <Link
                    href={`/meetings/upcoming/${encodeURIComponent(e.event_id)}`}
                    className="underline-offset-2 hover:underline"
                  >
                    {e.body ? bodyLabel(e.body) : e.title}
                  </Link>
                </div>
              </div>
              <div className="min-w-0">
                {shown.length > 0 ? (
                  // one item per line: the docket reads as a list, not a sentence
                  <ul className="text-[13px] leading-snug">
                    {shown.map((t) => (
                      <li key={t.slug} className="flex flex-wrap items-center gap-x-2 gap-y-0.5 py-[3px]">
                        <Link
                          href={`/topics/${t.slug}`}
                          className={`underline-offset-2 hover:underline ${t.hearing ? "font-semibold" : ""}`}
                        >
                          {t.name}
                        </Link>
                        {t.hearing ? hearingPill : <StatusBadge status={t.current_status} variant="outline" />}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <span className="text-[13px] text-muted">
                    {e.title}
                    {detail && !detail.has_agenda_text ? " · agenda not posted yet" : " · nothing tracked on this agenda"}
                  </span>
                )}
                {(more > 0 || e.agenda_url) && (
                  <div className="mt-1 flex gap-3 text-[12px] font-semibold text-muted">
                    {more > 0 && (
                      <Link
                        href={`/meetings/upcoming/${encodeURIComponent(e.event_id)}`}
                        className="underline underline-offset-2 hover:text-ink"
                      >
                        and {more} more
                      </Link>
                    )}
                    {e.agenda_url && (
                      <a href={e.agenda_url} target="_blank" className="underline underline-offset-2 hover:text-ink">
                        agenda
                      </a>
                    )}
                  </div>
                )}
              </div>
            </li>
          );
        })}
        {advisory.length > 0 && (
          <li className="grid gap-x-5 gap-y-1 py-3 text-[13px] sm:grid-cols-[120px_1fr]">
            <div className="font-semibold text-muted">Also ahead</div>
            <div className="leading-relaxed text-muted">
              {advisory.map((e, i) => (
                <span key={e.event_id}>
                  {i > 0 && " · "}
                  <Link
                    href={`/meetings/upcoming/${encodeURIComponent(e.event_id)}`}
                    className="text-body underline-offset-2 hover:underline"
                  >
                    {e.title.replace(/\s+(Regular )?Meeting$/i, "")}
                  </Link>
                  {e.starts_at && <> ({relativeDay(e.starts_at, today)})</>}
                </span>
              ))}
            </div>
          </li>
        )}
      </ul>
    </section>
  );
}

type Row =
  // a status move, carrying the vote that caused it when the record has both
  // (`also`: the other topics the same agenda item moved — one action, one row)
  | { kind: "move"; c: EntityChange; vote?: Decision; also: EntityChange[] }
  | { kind: "vote"; d: Decision };

function Kind({ row }: { row: Row }) {
  if (row.kind === "move") {
    return (
      <span className="flex flex-wrap items-center gap-1.5 text-[13px]">
        {row.c.from_status && (
          <>
            <StatusBadge status={row.c.from_status} variant="outline" />
            <span aria-hidden className="font-semibold text-ink">→</span>
          </>
        )}
        <StatusBadge status={row.c.to_status} />
        {row.vote?.tally && <span className="text-[12px] text-muted">· {row.vote.tally}</span>}
      </span>
    );
  }
  const d = row.d;
  return (
    <span className={`inline-block whitespace-nowrap rounded-full px-2.5 py-[3px] text-xs font-semibold ${d.tint}`}>
      {d.badge}
      {d.tally && <span className="font-medium"> · {d.tally}</span>}
    </span>
  );
}

function Moved({ rows, fresh, days }: { rows: Row[]; fresh: EntityChange[]; days: number }) {
  // where the first appearances came from: one sentence, not fifteen rows
  const byMeeting = new Map<number, { n: number; body: string; date: string }>();
  for (const c of fresh) {
    const cur = byMeeting.get(c.meeting_id) ?? { n: 0, body: c.body, date: c.date };
    cur.n += 1;
    byMeeting.set(c.meeting_id, cur);
  }
  const top = Array.from(byMeeting.values()).sort((a, b) => b.n - a.n)[0];
  return (
    <section>
      <SectionHead
        title={`What moved, last ${days} days`}
        aside={
          <>
            <Link href={`/topics?days=${days}`} className="underline underline-offset-2 hover:text-ink">
              all activity
            </Link>
            <a href={`${PUBLIC_API_URL}/entities/changes.atom`} className="underline underline-offset-2 hover:text-ink">
              feed
            </a>
          </>
        }
      />
      {rows.length === 0 && fresh.length === 0 ? (
        <p className="py-3 text-sm text-muted">No decisions or status changes in the window.</p>
      ) : (
        <ul className="divide-y divide-hairline">
          {rows.map((row, i) => {
            const href =
              row.kind === "move" ? `/topics/${row.c.slug}#m-${row.c.meeting_id}` : `/meetings/${row.d.meetingId}`;
            const name = row.kind === "move" ? row.c.name : row.d.title;
            const vote = row.kind === "move" ? row.vote : row.d;
            const why = [
              clip(row.kind === "move" ? unlabel(row.c.update_text) : row.d.text, 150),
              vote?.dissent.length ? `${vote.badge === "DENIED" ? "To approve" : "No"}: ${vote.dissent.join(", ")}.` : "",
            ]
              .filter(Boolean)
              .join(" ");
            const body = row.kind === "move" ? row.c.body : row.d.body;
            const date = row.kind === "move" ? row.c.date : row.d.date;
            return (
              <li key={i} className="grid gap-x-5 gap-y-1 py-3 md:grid-cols-[minmax(0,1.1fr)_auto_minmax(0,1.6fr)_110px]">
                <div className="min-w-0">
                  <Link href={href} className="text-[15px] font-semibold leading-snug underline-offset-2 hover:underline">
                    {clip(name, 90)}
                  </Link>
                  {row.kind === "move" && row.also.length > 0 && (
                    <div className="mt-0.5 text-[12px] leading-snug text-muted">
                      Same action:{" "}
                      {row.also.map((a, j) => (
                        <span key={a.id}>
                          {j > 0 && ", "}
                          <Link href={`/topics/${a.slug}#m-${a.meeting_id}`} className="underline-offset-2 hover:text-ink hover:underline">
                            {clip(a.name, 60)}
                          </Link>
                        </span>
                      ))}
                    </div>
                  )}
                </div>
                <div className="md:pt-0.5">
                  <Kind row={row} />
                </div>
                <div className="min-w-0 text-[13px] leading-relaxed text-body">{why}</div>
                <div className="text-[12px] text-muted md:text-right">
                  <BodyTag body={body} className="md:hidden" />
                  <span className="md:hidden"> · </span>
                  <span className="hidden md:inline">{bodyLabel(body).replace("City ", "")} · </span>
                  {fmtShort(date)}
                </div>
              </li>
            );
          })}
          {fresh.length > 0 && (
            <li className="py-3 text-[13px] text-muted">
              <Link href={`/topics?days=${days}`} className="underline-offset-2 hover:text-ink hover:underline">
                {cap(plural(fresh.length, "topic"))} first appeared on the record
                {top && top.n > 1 && byMeeting.size > 1
                  ? `, ${top.n} of them at the ${bodyLabel(top.body)} meeting on ${fmtShort(top.date)}`
                  : top && byMeeting.size === 1
                    ? `, all at the ${bodyLabel(top.body)} meeting on ${fmtShort(top.date)}`
                    : ""}
                .
              </Link>
            </li>
          )}
        </ul>
      )}
    </section>
  );
}

interface HotRow {
  bodies: string[]; // every body that named the topic: one row per topic, not per body
  topic: HotTopic;
  share: number;
  meetingsAsc: { id: number; title: string; date: string }[];
  cellMax: number;
}

function Attention({ panels }: { panels: { body: string; hot: HotTopicsResponse }[] }) {
  // A topic both bodies discussed is one line of attention, not two: sum its
  // time and lay every meeting in the window side by side, oldest first.
  const meetingsAsc = panels.flatMap((p) => p.hot.meetings).sort((a, b) => a.date.localeCompare(b.date));
  const windowSeconds = panels.reduce((n, p) => n + p.hot.window_seconds, 0);
  const cellMax = Math.max(1, ...panels.flatMap((p) => p.hot.topics.flatMap((t) => Object.values(t.per_meeting))));
  const bySlug = new Map<string, HotRow>();
  for (const { body, hot } of panels) {
    for (const topic of hot.topics) {
      const cur = bySlug.get(topic.slug);
      if (cur) {
        cur.bodies.push(body);
        cur.topic = {
          ...cur.topic,
          seconds: cur.topic.seconds + topic.seconds,
          per_meeting: { ...cur.topic.per_meeting, ...topic.per_meeting },
        };
      } else {
        bySlug.set(topic.slug, { bodies: [body], topic, share: 0, meetingsAsc, cellMax });
      }
    }
  }
  const rows = Array.from(bySlug.values());
  for (const r of rows) r.share = windowSeconds ? Math.round((r.topic.seconds / windowSeconds) * 100) : 0;
  rows.sort((a, b) => b.topic.seconds - a.topic.seconds);
  const shown = rows.slice(0, 8);
  const max = Math.max(1, ...shown.map((r) => r.topic.seconds));
  const transcribed = panels
    .filter((p) => p.hot.meetings.length)
    .map((p) => `${p.hot.meetings.length} ${bodyLabel(p.body)}`)
    .join(" and ");
  return (
    <section>
      <SectionHead
        title="Where the time went"
        aside={
          <Link href="/topics?view=hot" className="underline underline-offset-2 hover:text-ink">
            all hot topics
          </Link>
        }
      />
      {shown.length === 0 ? (
        <p className="py-3 text-sm text-muted">No transcribed meetings in the last 60 days yet.</p>
      ) : (
        <>
          <ul className="divide-y divide-hairline">
            {shown.map((r) => {
              const at = r.meetingsAsc.filter((m) => (r.topic.per_meeting[String(m.id)] ?? 0) > 0).length;
              return (
                <li key={r.topic.slug} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 py-2 sm:grid-cols-[minmax(0,1fr)_92px_minmax(80px,120px)_128px]">
                  <span className="flex min-w-0 items-center gap-2 text-[14px]">
                    <span aria-hidden className="flex shrink-0 gap-0.5">
                      {r.bodies.map((b) => (
                        <span key={b} className={`h-2 w-2 rounded-full ${bodyDot(b)}`} />
                      ))}
                    </span>
                    <Link href={`/topics/${r.topic.slug}`} className="truncate font-semibold underline-offset-2 hover:underline">
                      {r.topic.name}
                    </Link>
                    <StatusBadge status={r.topic.current_status} variant="outline" />
                  </span>
                  <span className="whitespace-nowrap text-right text-[13px] font-semibold tabular-nums">
                    {Math.round(r.topic.seconds / 60)} min
                    {r.share > 0 && <span className="font-normal text-muted"> · {r.share}%</span>}
                  </span>
                  <span className="hidden h-1.5 rounded-full bg-strong sm:block">
                    <span
                      className="block h-1.5 rounded-full bg-forest"
                      style={{ width: `${Math.max(4, (r.topic.seconds / max) * 100)}%` }}
                    />
                  </span>
                  <span
                    className="hidden items-center justify-end gap-1.5 sm:flex"
                    aria-label={`Discussed at ${at} of ${r.meetingsAsc.length} meetings`}
                  >
                    <span className="flex gap-[2px]">
                      {r.meetingsAsc.map((m) => {
                        const secs = r.topic.per_meeting[String(m.id)] ?? 0;
                        return (
                          <span
                            key={m.id}
                            title={`${fmtShort(m.date)} · ${m.title} · ${secs ? `${Math.round(secs / 60)} min` : "not mentioned"}`}
                            className={`block h-2 w-2 rounded-[2px] ${secs ? "bg-ink" : "border border-ink/20"}`}
                            style={secs ? { opacity: 0.3 + 0.7 * (secs / r.cellMax) } : undefined}
                          />
                        );
                      })}
                    </span>
                    <span className="whitespace-nowrap text-[11px] tabular-nums text-muted">
                      {at} of {r.meetingsAsc.length}
                    </span>
                  </span>
                </li>
              );
            })}
          </ul>
          <p className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px] text-muted">
            {panels.map((p) => (
              <span key={p.body} className="flex items-center gap-1.5">
                <span aria-hidden className={`h-2 w-2 rounded-full ${bodyDot(p.body)}`} />
                {bodyLabel(p.body)}
              </span>
            ))}
            <span>Named discussion time across {transcribed || "no"} transcribed meetings, last 60 days. Percent is the share of all those hours; each square is one meeting, oldest first, with a count of the meetings that named the topic.</span>
          </p>
        </>
      )}
    </section>
  );
}

// ---------------------------------------------------------------------------

const NO_HOT: HotTopicsResponse = { meetings: [], topics: [], window_seconds: 0 };
// Council meets about every other week, so a 7-day window left every other
// briefing empty. Two weeks always holds the last regular meeting.
const WINDOW_DAYS = 14;
// a hearing this far out leads the page; beyond that, the last meeting does
const LEDE_DAYS = 10;
// the docket looks this far ahead
const DOCKET_DAYS = 21;
const NO_CHANGES: ChangesResponse = { days: WINDOW_DAYS, since: "", changes: [] };

export default async function Briefing() {
  // A front page of independent parts: one failing endpoint blanks its own
  // part, not the page. Only the meetings list is load-bearing enough to fall
  // through to the error boundary.
  await getJurisdiction();
  const bodies = hotBodies();
  const [meetings, hots, upcoming, changes] = await Promise.all([
    api.meetings(new URLSearchParams({ limit: "8" })),
    Promise.all(bodies.map((b) => api.hotTopics(b.key).catch(() => NO_HOT))),
    api.upcoming().catch(() => [] as UpcomingEvent[]),
    api.changes(WINDOW_DAYS, 100).catch(() => NO_CHANGES),
  ]);
  const today = localDay(new Date());

  // The record: meetings in the same window the change feed uses. When
  // nothing met in that window, fall back to the last meeting and say so.
  const withItems = meetings.filter((m) => m.agenda_item_count > 0);
  const inWindow = changes.since ? withItems.filter((m) => m.date >= changes.since) : [];
  const stale = inWindow.length === 0;
  const chosen = (stale ? withItems.slice(0, 1) : inWindow).slice(0, 4);

  // The docket: tracked bodies get their agenda read; advisory boards are listed.
  const ahead = upcoming.filter(
    (e) => e.in_progress || (e.starts_at && daysBetween(today, dayOf(e.starts_at)) >= 0 && daysBetween(today, dayOf(e.starts_at)) <= DOCKET_DAYS),
  );
  const tracked = ahead.filter((e) => e.body).slice(0, 5);
  const advisory = ahead.filter((e) => !e.body).slice(0, 6);

  const [details, docketDetails] = await Promise.all([
    Promise.all(chosen.map((m) => api.meeting(String(m.id)).catch(() => null))),
    Promise.all(tracked.map((e) => api.upcomingDetail(e.event_id).catch(() => null))),
  ]);
  const meetingDetails = details.filter((m): m is MeetingDetail => m !== null);
  const docket = tracked.map((e, i) => docketEntry(e, docketDetails[i]));

  const decisions = deriveDecisions(meetingDetails);
  const substantive = decisions.filter((d) => !isConsent(d));
  const contested = substantive.filter((d) => d.split || d.badge === "FAILED" || d.badge === "DENIED");

  // The lede, in order of consequence: a hearing within days, a contested
  // vote, the next meeting with tracked business, then the plain count.
  const soonHearing = docket.find(
    (x) => x.hearings.length > 0 && x.event.starts_at && daysBetween(today, dayOf(x.event.starts_at)) <= LEDE_DAYS,
  );
  const nextBusiness = docket.find((x) => x.rest.length > 0 || x.hearings.length > 0);
  const lede: Lede = soonHearing
    ? hearingLede(soonHearing, today)
    : contested[0]
      ? contestedLede(contested[0])
      : nextBusiness
        ? meetingLede(nextBusiness, today)
        : countLede(decisions, changes, meetingDetails, stale);

  // The ledger: contested votes, then status moves, then the rest of the votes.
  // A vote that moved a topic's status is one event, not two rows: the move
  // keeps the row and borrows the vote's tally.
  const moves = changes.changes.filter((c) => c.kind === "status_change");
  const fresh = changes.changes.filter((c) => c.kind !== "status_change");
  // One agenda item often moves several tracked topics at once (the plan, the
  // code chapter it amends): that is one action, so it gets one row, led by
  // the topic the item is named for. The consent agenda is the exception: it
  // bundles unrelated matters under one vote, so its topics stay separate.
  const absorbed = new Set<Decision>();
  const named = (d: Decision, c: EntityChange) => d.title.toLowerCase().includes(c.name.toLowerCase());
  const instrument = (c: EntityChange) => (c.entity_type === "ordinance" || c.entity_type === "resolution" ? 1 : 0);
  const groups = new Map<string, EntityChange[]>();
  for (const c of moves) {
    const item = c.agenda_item_label
      ? decisions.find((d) => d.meetingId === c.meeting_id && d.label === c.agenda_item_label)
      : undefined;
    const key = c.agenda_item_label && !(item && isConsent(item)) ? `${c.meeting_id}:${c.agenda_item_label}` : `c${c.id}`;
    groups.set(key, [...(groups.get(key) ?? []), c]);
  }
  const moveRows = Array.from(groups.values()).map((group): Row => {
    const vote =
      decisions.find((d) => d.meetingId === group[0].meeting_id && !absorbed.has(d) && group.some((c) => named(d, c))) ??
      decisions.find(
        (d) => d.meetingId === group[0].meeting_id && d.label !== null && d.label === group[0].agenda_item_label && !isConsent(d) && !absorbed.has(d),
      );
    if (vote) absorbed.add(vote);
    const [c, ...also] = [...group].sort(
      (a, b) =>
        Number(!!vote && named(vote, b)) - Number(!!vote && named(vote, a)) ||
        instrument(a) - instrument(b) ||
        (b.update_text?.length ?? 0) - (a.update_text?.length ?? 0),
    );
    return { kind: "move", c, vote, also };
  });
  const voteRow = (d: Decision): Row => ({ kind: "vote", d });
  const rows: Row[] = [
    ...contested.filter((d) => !absorbed.has(d)).map(voteRow),
    ...moveRows,
    ...substantive.filter((d) => !contested.includes(d) && !absorbed.has(d)).map(voteRow),
    ...decisions.filter((d) => isConsent(d) && !absorbed.has(d)).map(voteRow),
  ].slice(0, 10);

  const latest = meetings[0] ? formatDate(meetings[0].date) : "";

  return (
    <div className="mx-auto max-w-[1180px] px-4 pb-16 pt-6 sm:px-8">
      <Masthead latest={latest} />
      <div className="mb-6">
        <LedeBlock lede={lede} />
      </div>
      {electionInNews(today) && (
        <div className="mb-4">
          <ElectionBand ahead={electionAhead(today)} />
        </div>
      )}
      <div className="mb-10">
        <AskBand election={electionAhead(today)} />
      </div>
      <div className="flex flex-col gap-10">
        <Docket entries={docket} advisory={advisory} today={today} />
        <Moved rows={rows} fresh={fresh} days={changes.days} />
        <Attention
          panels={bodies.map((b, i) => ({ body: b.key, hot: hots[i] }))}
        />
      </div>
    </div>
  );
}
