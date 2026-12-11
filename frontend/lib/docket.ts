import type { UpcomingAgendaTopic, UpcomingDetail, UpcomingEvent } from "@/lib/api";

// The docket: upcoming meetings with what's on them. Shared by the briefing
// and the map home page's "Coming up" band.

/** YYYY-MM-DD in the city's own time zone, so "today" and "tomorrow" hold
 * whether the page renders in Virginia or on a UTC box. */
export const CITY_TZ = "America/New_York";
export const localDay = (d: Date) => d.toLocaleDateString("en-CA", { timeZone: CITY_TZ });
export const daysBetween = (fromDay: string, toDay: string) =>
  Math.round((Date.parse(toDay) - Date.parse(fromDay)) / 86_400_000);
export const dayOf = (iso: string) => iso.slice(0, 10);

// agenda furniture that is tracked as a topic but is never the news
const BOILERPLATE =
  /personnel|closed (session|meeting)|remote participation|city hall|appointment|proclamation|heritage month|safety month|\bminutes\b|adjourn|call to order|comment period|pledge|council chambers/i;
export const substantiveTopic = (t: UpcomingAgendaTopic) => !BOILERPLATE.test(t.name);
// what's concretely being decided outranks the plan it's decided under
const TYPE_RANK: Record<string, number> = { location: 0, project: 1, case_number: 2, ordinance: 3, resolution: 4 };
const typeRank = (t: UpcomingAgendaTopic) => TYPE_RANK[t.entity_type] ?? 5;
export const byConcreteness = (a: UpcomingAgendaTopic, b: UpcomingAgendaTopic) =>
  typeRank(a) - typeRank(b) || b.update_count - a.update_count;

export interface DocketEntry {
  event: UpcomingEvent;
  detail: UpcomingDetail | null;
  hearings: UpcomingAgendaTopic[];
  rest: UpcomingAgendaTopic[];
}

export function docketEntry(event: UpcomingEvent, detail: UpcomingDetail | null): DocketEntry {
  const topics = (detail?.topics ?? []).filter(substantiveTopic);
  const hearings = topics.filter((t) => t.hearing).sort(byConcreteness);
  const rest = topics.filter((t) => !t.hearing).sort((a, b) => b.update_count - a.update_count);
  return { event, detail, hearings, rest };
}

/** Meetings starting today through `days` ahead (or in progress). */
export function ahead(upcoming: UpcomingEvent[], today: string, days: number): UpcomingEvent[] {
  return upcoming.filter(
    (e) =>
      e.in_progress ||
      (e.starts_at && daysBetween(today, dayOf(e.starts_at)) >= 0 && daysBetween(today, dayOf(e.starts_at)) <= days),
  );
}

export const ASK_SUGGESTIONS = [
  "What has the council decided about affordable housing this year?",
  "What did the council decide about accessory dwelling units?",
  "What's happening with the Fairfax Circle Small Area Plan?",
];
