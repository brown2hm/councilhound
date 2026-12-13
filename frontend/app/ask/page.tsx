"use client";

import Image from "next/image";
import Link from "next/link";
import { Suspense, useEffect, useRef, useState, type MouseEvent } from "react";
import { useSearchParams } from "next/navigation";
import FollowTopic from "@/components/FollowTopic";
import { useTurnstile } from "@/components/Turnstile";
import Markdown from "@/components/Markdown";
import StatusBadge from "@/components/StatusBadge";
import { askSuggestions } from "@/lib/docket";
import { ELECTION_QUESTION, electionAheadNow } from "@/lib/election";
import { authConfig, getMe, type AskCount, type AuthConfig } from "@/lib/account";
import { jurisdiction } from "@/lib/jurisdiction";
import { formatDate, type AskMember, type AskResponse, type AskStreamEvent, type Citation } from "@/lib/api";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

// until Election Day, one of the starters is about the ballot
const starters = () => (electionAheadNow() ? [ELECTION_QUESTION, ...askSuggestions().slice(0, 2)] : askSuggestions());

function fmtTime(s: number) {
  return `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
}

/** Turn [n] and [n, m] citation markers into links to the source rows.
 * Markers the record cited but did not return become plain, greyed text
 * (Markdown renders them as ordinary brackets). */
function linkifyCitations(answer: string, indexes: Set<number>, turn: number): string {
  return answer.replace(/\[(\d+(?:\s*,\s*\d+)*)\]/g, (marker, list: string) =>
    list
      .split(",")
      .map((n) => n.trim())
      .map((n) => (indexes.has(Number(n)) ? `[\\[${n}\\]](#source-${turn}-${n})` : `\\[${n}\\]`))
      .join(" "),
  );
}

/** The answer's first line is its statement; the rest is the reasoning. */
function splitAnswer(answer: string): { lead: string; rest: string } {
  const lines = answer.trim().split("\n");
  const first = lines[0] ?? "";
  // only promote a short prose line, not a heading or a bullet
  if (first.length > 220 || /^[-*#]/.test(first)) return { lead: "", rest: answer };
  return { lead: first, rest: lines.slice(1).join("\n").trim() };
}

// what the link under each source opens, by kind of source
const LINK_LABEL: Record<string, string> = {
  transcript: "Watch this moment",
  agenda_item: "Open the meeting record",
  vote: "Open the roll call",
  timeline: "Open the meeting record",
  document: "Open the document",
  profile: "Full history",
  wiki: "Read the wiki page",
  project: "Official project page",
  impact: "Impact analysis",
  member: "Member record",
  comparison: "All members",
  commentary: "Topic history",
  term: "Official term schedule",
  roster: "Official roster",
  district: "Official district list",
  upcoming: "Open the agenda",
  candidate: "Open the outside source",
  web: "Open the web page",
  forum: "Watch this moment",
  meeting: "Open the meeting",
};

// sources from outside the meeting record, tagged so a reader can tell them apart
const OUTSIDE = new Set(["candidate", "web", "forum"]);

// sources that are records or summaries, not words someone said or wrote
const NOT_QUOTED = new Set(["member", "comparison", "term", "roster", "district", "profile", "project", "impact", "vote", "timeline", "candidate", "web", "meeting", "forum"]);

// sources shown before "Show all" on narrow screens; wide screens scroll the full list
const SOURCES_PREVIEW = 4;

function SourceRow({ c, turn, folded }: { c: Citation; turn: number; folded?: boolean }) {
  const where = [
    c.title || c.meeting_title,
    c.kind === "transcript" && c.start_seconds != null ? `at ${fmtTime(c.start_seconds)}` : null,
  ]
    .filter(Boolean)
    .join(" · ");
  const excerpt = c.excerpt.trim().replace(/[.,;]+$/, "");
  const label = LINK_LABEL[c.kind] ?? "Open the source";
  return (
    <li id={`source-${turn}-${c.index}`} className={`${folded ? "max-lg:hidden " : ""}grid scroll-mt-24 grid-cols-[26px_minmax(0,1fr)] gap-2 border-t border-hairline py-2.5 transition-colors duration-500 target:bg-callout`}>
      <span className="mt-0.5 inline-flex h-[18px] min-w-[18px] items-center justify-center rounded-md bg-card px-1.5 text-[11px] font-bold text-tint-ochre-text">
        {c.index}
      </span>
      <div className="min-w-0">
        <div className="text-[13px]">
          {OUTSIDE.has(c.kind) && (
            <span className="mr-1.5 rounded bg-card px-1.5 py-px text-[10px] font-semibold uppercase tracking-[0.6px] text-muted">
              Outside the record
            </span>
          )}
          {c.date && <span className="font-semibold tabular-nums">{formatDate(c.date)} · </span>}
          <span className="text-muted">{where}</span>
        </div>
        <p className="mt-0.5 whitespace-pre-line text-[12px] leading-[1.45] text-muted">
          {NOT_QUOTED.has(c.kind) ? `${excerpt}…` : `“${excerpt}…”`}
        </p>
        {c.link &&
          (c.link.startsWith("/") ? (
            <Link href={c.link} className="text-[12px] font-semibold text-muted underline underline-offset-2 hover:text-ink">
              {label}
            </Link>
          ) : (
            <a href={c.link} target="_blank" className="text-[12px] font-semibold text-muted underline underline-offset-2 hover:text-ink">
              {label}
            </a>
          ))}
      </div>
    </li>
  );
}

/** "On the Nov 3, 2026 ballot" / "Appointed · term ends Dec 31, 2027". */
function seatLine(m: AskMember): string | null {
  const t = m.term;
  if (!t) return null;
  if (t.selection === "appointed") {
    return `Appointed${t.appointed_by ? ` by the ${t.appointed_by}` : ""}${t.term_ends ? ` · term ends ${formatDate(t.term_ends)}` : ""}`;
  }
  if (t.next_election) {
    const when = formatDate(t.next_election);
    if (t.on_ballot === true) return `On the ${when} ballot`;
    if (t.on_ballot === false) return `Not on the ${when} ballot`;
    return `Seat up ${when}`;
  }
  return t.term_ends ? `Term ends ${formatDate(t.term_ends)}` : null;
}

// how many earlier turns go with a follow-up (the API's cap)
const HISTORY_TURNS = 4;
// the API's per-answer cap on a history turn
const HISTORY_ANSWER_CHARS = 8000;

interface Turn {
  question: string;
  result: AskResponse;
}

/** One answer: the reasoning with its topic and member cards, and its
 * sources beside it. Each turn numbers its sources from 1, so anchors carry
 * the turn. Only the latest answer keeps its sources open; an earlier one
 * folds them to a single line the reader can reopen. */
function Answer({ result, turn, latest }: { result: AskResponse; turn: number; latest: boolean }) {
  const indexes = new Set(result.citations.map((c) => c.index));
  // dated sources in date order, then the undated records (rosters, member summaries)
  const sources = [...result.citations].sort(
    (a, b) => (a.date ? 0 : 1) - (b.date ? 0 : 1) || (a.date ?? "").localeCompare(b.date ?? "") || a.index - b.index,
  );
  const cited = Array.from(result.answer.matchAll(/\[(\d+(?:\s*,\s*\d+)*)\]/g), (m) => m[1]);
  const missing = new Set(cited.flatMap((list) => list.split(",").map((n: string) => Number(n.trim()))).filter((n) => !indexes.has(n))).size;
  const { lead, rest } = splitAnswer(result.answer);
  const topics = result.topics ?? [];
  const members = result.members ?? [];
  const [showAll, setShowAll] = useState(false);
  const [jumpTo, setJumpTo] = useState<string | null>(null);
  // the reader's own choice wins over the default for the turn's place in the thread
  const [opened, setOpened] = useState<boolean | null>(null);
  const open = opened ?? latest;

  // a citation number whose source is folded away opens the list first,
  // then jumps once the row is on the page
  function onCitation(e: MouseEvent) {
    const link = (e.target as HTMLElement).closest(`a[href^="#source-${turn}-"]`);
    const id = link?.getAttribute("href")?.slice(1);
    const row = id ? document.getElementById(id) : null;
    if (!id || !row || row.offsetParent !== null) return;
    e.preventDefault();
    setOpened(true);
    setShowAll(true);
    setJumpTo(id);
  }

  useEffect(() => {
    if (!jumpTo) return;
    // the hash keeps the :target highlight; setting it alone doesn't scroll here
    if (location.hash !== `#${jumpTo}`) location.hash = jumpTo;
    document.getElementById(jumpTo)?.scrollIntoView({ block: "center" });
    setJumpTo(null);
  }, [jumpTo]);

  return (
    <div className="grid gap-x-14 gap-y-8 lg:grid-cols-[minmax(0,1fr)_400px]" onClick={onCitation}>
      <div className="min-w-0">
        {lead && (
          <div className="mb-4 text-[26px] font-medium leading-[1.3] tracking-[-0.4px] text-ink [&_a]:no-underline [&_p]:mb-0">
            <Markdown>{linkifyCitations(lead, indexes, turn)}</Markdown>
          </div>
        )}
        <div className="text-[15px] leading-[1.6] text-body-strong [&_a]:rounded-md [&_a]:bg-card [&_a]:px-1.5 [&_a]:text-[11px] [&_a]:font-bold [&_a]:text-tint-ochre-text [&_a]:no-underline">
          <Markdown>{linkifyCitations(rest, indexes, turn)}</Markdown>
        </div>

        {topics.length > 0 && (
          <div className="mt-5 flex flex-wrap items-center justify-between gap-x-4 gap-y-3 rounded-2xl bg-card px-[18px] py-3.5">
            <div className="min-w-0">
              <div className="text-[11px] font-semibold uppercase tracking-[1px] text-muted">
                About {topics.length === 1 ? "this topic" : "these topics"}
              </div>
              <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-1">
                {topics.map((t) => (
                  <span key={t.slug} className="inline-flex items-center gap-1.5 text-base font-semibold">
                    <Link
                      href={t.official_slug ? `/development/${t.official_slug}` : `/topics/${t.slug}`}
                      className="underline underline-offset-2 hover:text-ink"
                    >
                      {t.name}
                    </Link>
                    <StatusBadge status={t.current_status} />
                  </span>
                ))}
              </div>
              {topics.length === 1 && (
                <div className="text-[12px] text-muted">
                  {topics[0].update_count} update{topics[0].update_count === 1 ? "" : "s"} on the record
                </div>
              )}
            </div>
            <div className="flex flex-wrap gap-2">
              <FollowTopic entitySlug={topics[0].slug} />
              <Link
                href={`/topics/${topics[0].slug}`}
                className="rounded-xl border border-hairline bg-canvas px-4 py-2 text-sm font-semibold hover:border-ink"
              >
                Full history
              </Link>
            </div>
          </div>
        )}

        {members.length > 0 && (
          <div className="mt-3 rounded-2xl bg-card px-[18px] py-3.5">
            <div className="text-[11px] font-semibold uppercase tracking-[1px] text-muted">
              About {members.length === 1 ? "this member" : "these members"}
            </div>
            <ul className="mt-1 grid gap-x-6 gap-y-1.5 sm:grid-cols-2">
              {members.map((m) => {
                const seat = seatLine(m);
                return (
                  <li key={m.slug} className="min-w-0">
                    <Link href={`/members/${m.slug}`} className="text-base font-semibold underline underline-offset-2 hover:text-ink">
                      {m.name}
                    </Link>
                    <span className="text-[13px] text-muted"> · {m.roles.join(", ")}</span>
                    {seat && <div className="text-[12px] text-body">{seat}</div>}
                  </li>
                );
              })}
            </ul>
            {members.some((m) => m.term) && (
              <div className="mt-1.5 text-[11px] text-muted">
                Term dates checked {formatDate(members.find((m) => m.term)!.term!.verified)} against official sources.
              </div>
            )}
          </div>
        )}
      </div>

      {/* on wide screens the list keeps to the viewport and scrolls on its own, so a
          long one doesn't push the next question far below the answer */}
      <aside className={`min-w-0 lg:self-start ${open ? "lg:sticky lg:top-6 lg:flex lg:max-h-[calc(100dvh-3rem)] lg:flex-col" : ""}`}>
        <div className="mb-0.5 flex items-baseline justify-between gap-3">
          <h3 className="text-base font-semibold">Sources</h3>
          {latest ? (
            <span className="text-[12px] text-muted">{sources.length}, in date order</span>
          ) : (
            <button
              type="button"
              onClick={() => setOpened(!open)}
              aria-expanded={open}
              aria-controls={`sources-${turn}`}
              className="text-[13px] font-semibold text-muted underline underline-offset-2 hover:text-ink"
            >
              {open ? "Hide" : `Show ${sources.length === 1 ? "the 1 source" : `all ${sources.length} sources`}`}
            </button>
          )}
        </div>
        {/* folded rows stay in the page so a citation number can still find its source */}
        <div id={`sources-${turn}`} className={open ? "lg:flex lg:min-h-0 lg:flex-1 lg:flex-col" : "hidden"}>
          <p className="mb-1 text-[12px] text-muted">
            Click a number in the answer to jump to it.
            {missing > 0 && ` ${missing} cited source${missing === 1 ? " was" : "s were"} not returned and stay unlinked.`}
          </p>
          <ul className="lg:-mr-3 lg:min-h-0 lg:flex-1 lg:overflow-y-auto lg:overscroll-contain lg:pr-3 lg:[scrollbar-width:thin]">
            {sources.map((c, i) => (
              <SourceRow key={c.index} c={c} turn={turn} folded={!showAll && i >= SOURCES_PREVIEW} />
            ))}
            {sources.length === 0 && <li className="border-t border-hairline py-3 text-sm text-muted">No sources were returned for this answer.</li>}
          </ul>
          {sources.length > SOURCES_PREVIEW && (
            <button
              type="button"
              onClick={() => setShowAll((v) => !v)}
              aria-expanded={showAll}
              className="mt-1 w-full border-t border-hairline pt-2.5 text-left text-[13px] font-semibold text-muted underline underline-offset-2 hover:text-ink lg:hidden"
            >
              {showAll ? "Show fewer sources" : `Show all ${sources.length} sources`}
            </button>
          )}
        </div>
      </aside>
    </div>
  );
}

/** A question as its own turn in the thread, set over the answer column. */
function Asked({ question, id }: { question: string; id?: string }) {
  return (
    <div id={id} className="mb-5 flex scroll-mt-24 justify-end lg:pr-[456px]">
      <h2 className="max-w-[min(100%,620px)] rounded-2xl rounded-br-md bg-card px-4 py-2.5 text-base font-medium leading-[1.4] text-ink">
        <span className="sr-only">You asked: </span>
        {question}
      </h2>
    </div>
  );
}

function AskInner() {
  const searchParams = useSearchParams();
  const [draft, setDraft] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  // the question in flight
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [steps, setSteps] = useState<string[]>([]);
  // today's count against the cap, and whether a sign-in would lift it
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [signedIn, setSignedIn] = useState<boolean | null>(null);
  const [count, setCount] = useState<AskCount | null>(null);
  const [needSignIn, setNeedSignIn] = useState(false);
  const [needsClick, getToken] = useTurnstile(signedIn === false ? config?.turnstile_site_key : null);
  const autoSubmitted = useRef(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const loading = pending !== null;

  // one box takes the first question and every follow-up
  async function submit(q: string) {
    if (q.trim().length < 3 || loading) return;
    const earlier = turns;
    setPending(q);
    setDraft("");
    setError(null);
    setNeedSignIn(false);
    setSteps([]);
    try {
      // newline-delimited JSON: a line per lookup the hound makes, then the answer.
      // Anonymous questions carry a fresh person check; signed-in ones the cookie.
      const send = async () => {
        const headers: Record<string, string> = { "Content-Type": "application/json" };
        const token = signedIn ? null : await getToken();
        if (token) headers["X-Turnstile-Token"] = token;
        return fetch(`${API}/ask/stream`, {
          method: "POST",
          credentials: "include",
          headers,
          body: JSON.stringify({
            question: q,
            history: earlier.slice(-HISTORY_TURNS).map((t) => ({
              question: t.question,
              answer: t.result.answer.slice(0, HISTORY_ANSWER_CHARS),
            })),
          }),
        });
      };
      let resp = await send();
      if (!resp.ok || !resp.body) {
        let detail: string | { code?: string; message?: string } = "";
        try {
          detail = (await resp.json()).detail ?? "";
        } catch {}
        const code = typeof detail === "object" ? detail.code : undefined;
        // a check that went stale gets one fresh try
        if (code === "challenge") resp = await send();
        if (!resp.ok || !resp.body) {
          if (code === "anon_limit") setNeedSignIn(true);
          const message = typeof detail === "string" ? detail : detail.message;
          throw new Error(message || `The hound hit a snag (error ${resp.status}). Try again in a minute.`);
        }
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffered = "";
      let answer: AskResponse | null = null;
      const handle = (line: string) => {
        if (!line.trim()) return;
        const event = JSON.parse(line) as AskStreamEvent;
        if (event.type === "step") setSteps((s) => (s.includes(event.label) ? s : [...s, event.label]));
        else if (event.type === "error") throw new Error(event.message);
        else answer = event;
      };
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffered += decoder.decode(value, { stream: true });
        const lines = buffered.split("\n");
        buffered = lines.pop() ?? "";
        lines.forEach(handle);
      }
      handle(buffered);
      if (!answer) throw new Error("The answer was cut off. Try again in a minute.");
      const result: AskResponse = answer;
      setTurns([...earlier, { question: q, result }]);
      setCount((c) => (c ? { ...c, used: c.used + 1 } : c));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong");
      // hand the question back so it can be sent again, unless a new one was started
      setDraft((d) => d || q);
    } finally {
      setPending(null);
    }
  }

  function startOver() {
    setTurns([]);
    setError(null);
    setDraft("");
    // drop ?q= so a reload doesn't ask the first question again
    window.history.replaceState(null, "", "/ask");
    inputRef.current?.focus();
  }

  useEffect(() => {
    authConfig().then(setConfig).catch(() => {});
    getMe()
      .then((me) => {
        setSignedIn(me.signed_in);
        setCount(me.ask);
      })
      .catch(() => setSignedIn(false));
  }, []);

  // a ?q= link asks right away, once we know whether this is a signed-in visit
  useEffect(() => {
    const q = searchParams.get("q");
    if (q && signedIn !== null && !autoSubmitted.current) {
      autoSubmitted.current = true;
      submit(q);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signedIn]);

  // a follow-up, and then its answer, start at the top of the window
  useEffect(() => {
    const id = pending !== null ? (turns.length > 0 ? "asked-pending" : null) : turns.length > 1 ? `asked-${turns.length - 1}` : null;
    if (id) document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [pending, turns.length]);

  // when an answer lands the box is ready for the next question; not on touch
  // screens, where focus would raise the keyboard over the answer
  useEffect(() => {
    if (turns.length > 0 && window.matchMedia("(pointer: fine)").matches) inputRef.current?.focus({ preventScroll: true });
  }, [turns.length]);

  const inThread = turns.length > 0 || loading;

  // one live region for both states so a screen reader is told the answer
  // is being fetched, and told when it fails
  const status = (
    <div role="status" aria-live="polite" className={inThread ? "lg:pr-[456px]" : "mt-4"}>
      {loading && (
        <div className="text-sm text-muted">
          <div className="flex items-center gap-2.5">
            <Image src="/brand/hound.png" alt="" width={32} height={28} className="h-7 w-auto" />
            {needsClick ? "One quick check first: confirm you're a person in the box that just appeared." : "Sniffing through the record…"}
          </div>
          {steps.length > 0 && (
            <ol className="ml-[42px] mt-1.5 space-y-0.5 text-[13px]">
              {steps.map((s, i) => (
                <li key={s} className={i === steps.length - 1 ? "text-body" : "text-muted-soft"}>
                  {s}
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
      {error && (
        <p className="text-sm text-tint-rust-text">
          {error}
          {needSignIn && (
            <>
              {" "}
              <Link href="/account?next=/ask" className="font-semibold underline underline-offset-2">
                Sign in
              </Link>
            </>
          )}
        </p>
      )}
    </div>
  );
  // how many questions are left today; for anonymous visitors, the way to more
  const left = count ? Math.max(0, count.limit - count.used) : null;
  const allowance =
    left === null || (signedIn && left > 5) ? null : (
      <p className="mt-2 text-[12px] text-muted">
        {left} of {count!.limit} questions left today
        {!signedIn && config && (
          <>
            {" · "}
            <Link href="/account?next=/ask" className="font-semibold underline underline-offset-2 hover:text-ink">
              Sign in
            </Link>{" "}
            for {config.ask.user_per_day} a day
          </>
        )}
      </p>
    );
  // only the latest answer's suggestions: earlier ones have been moved past
  const suggestions = turns.at(-1)?.result.follow_ups ?? [];
  // an answer drawing on candidate sources points to the full ballot guide
  const aboutElection =
    electionAheadNow() && (turns.at(-1)?.result.citations ?? []).some((c) => c.kind === "candidate");

  const heading = (
    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
      <Image src="/brand/hound.png" alt="" width={34} height={30} className="h-[30px] w-auto" />
      <h1 className="font-display text-lg font-semibold tracking-[-0.3px]">Ask the hound</h1>
      <span className="text-[13px] text-muted">Answers only from the public record, with sources you can check.</span>
    </div>
  );

  const composer = (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        submit(draft);
      }}
      className="flex items-center gap-2 rounded-[14px] border border-ink bg-white p-1.5 pl-4"
    >
      <input
        ref={inputRef}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        placeholder={
          inThread ? "Ask a follow-up — “How did each member vote?”" : jurisdiction()?.display.ask_placeholder || "What has the council decided about affordable housing this year?"
        }
        aria-label={inThread ? "Your follow-up question" : "Your question"}
        className="min-w-0 flex-1 bg-transparent text-base outline-none placeholder:text-muted-soft"
      />
      <button
        disabled={loading || draft.trim().length < 3}
        className="shrink-0 rounded-[9px] bg-ink px-[18px] py-2.5 text-sm font-semibold leading-none text-white hover:bg-ink-active disabled:opacity-60"
      >
        {needsClick ? "Confirm in the box" : loading ? "Searching…" : "Ask"}
      </button>
    </form>
  );

  if (!inThread) {
    return (
      <div className="mx-auto max-w-[760px] px-4 pb-16 pt-12 sm:px-8">
        <div className="mb-2">{heading}</div>
        {composer}
        {allowance}
        {status}
        {!error && (
          <div className="mt-5 flex flex-wrap gap-2">
            {starters().map((s) => (
              <button
                key={s}
                onClick={() => submit(s)}
                className="rounded-full bg-card px-4 py-2 text-sm font-medium text-body hover:bg-strong"
              >
                {s}
              </button>
            ))}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-[1280px] px-4 pt-10 sm:px-8">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        {heading}
        <button
          type="button"
          onClick={startOver}
          disabled={loading}
          className="rounded-xl border border-hairline bg-canvas px-3.5 py-1.5 text-[13px] font-semibold hover:border-ink disabled:opacity-60"
        >
          New question
        </button>
      </div>

      {turns.map((t, i) => (
        <section key={i} aria-label={`Answer to: ${t.question}`} className={i === 0 ? "mt-7" : "mt-10 border-t border-hairline pt-8"}>
          <Asked question={t.question} id={`asked-${i}`} />
          <Answer result={t.result} turn={i} latest={i === turns.length - 1 && !loading} />
        </section>
      ))}

      <div className={turns.length === 0 ? "mt-7" : loading ? "mt-10 border-t border-hairline pt-8" : "mt-6"}>
        {/* tall enough while searching that the new question can reach the top of the window */}
        {pending !== null && (
          <div className={turns.length > 0 ? "min-h-[70dvh]" : ""}>
            <Asked question={pending} id="asked-pending" />
            {status}
          </div>
        )}
        {pending === null && status}
      </div>

      {turns.length > 0 && (
        <p className="mt-8 text-[12px] text-muted lg:pr-[456px]">
          Summaries are machine-generated from the meeting record. Check the source before relying on a detail.
          {turns.length > HISTORY_TURNS && ` Follow-ups draw on the last ${HISTORY_TURNS} answers.`}
        </p>
      )}

      {!loading && (suggestions.length > 0 || aboutElection) && (
        <div className="mt-6 lg:pr-[456px]">
          <div className="mb-1.5 text-[11px] font-semibold uppercase tracking-[1px] text-muted">Ask next</div>
          <div className="flex flex-wrap gap-2">
            {aboutElection && (
              <Link
                href="/election"
                className="rounded-full bg-forest-deep px-4 py-2 text-left text-sm font-semibold text-white hover:bg-forest"
              >
                Compare every candidate side by side on the election page →
              </Link>
            )}
            {suggestions.map((s) => (
              <button
                key={s}
                onClick={() => submit(s)}
                className="rounded-full bg-card px-4 py-2 text-left text-sm font-medium text-body hover:bg-strong"
              >
                {s}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* the box stays at the foot of the window, over the answer column only,
          so the sources beside it are never covered */}
      <div className="pointer-events-none sticky bottom-0 z-10 lg:pr-[456px]">
        <div className="h-6 bg-gradient-to-t from-canvas to-transparent" />
        <div className="pointer-events-auto bg-canvas pb-[max(1rem,env(safe-area-inset-bottom))]">
          {composer}
          {allowance}
        </div>
      </div>
    </div>
  );
}

export default function AskPage() {
  return (
    <Suspense>
      <AskInner />
    </Suspense>
  );
}
