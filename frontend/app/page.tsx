import Briefing from "@/app/briefing/page";
import HomeBand from "@/components/HomeBand";
import MapHome from "@/components/MapHome";
import { api, type ProjectChangesResponse, type UpcomingEvent } from "@/lib/api";
import { ahead, docketEntry, localDay } from "@/lib/docket";
import { getJurisdiction } from "@/lib/jurisdiction";

export const dynamic = "force-dynamic";

export async function generateMetadata() {
  const j = await getJurisdiction();
  if (!j.features.project_changes) {
    return {
      title: { absolute: `CouncilHound — the week in ${j.identity.short_name} government` },
      description: `The week in ${j.identity.short_name} government: decisions, contested votes and what's next.`,
    };
  }
  // "the City of Fairfax" / "Fairfax County"
  const place = /^(City|Town) of /.test(j.identity.short_name) ? `the ${j.identity.short_name}` : j.identity.short_name;
  return {
    title: { absolute: `CouncilHound — what changed in ${place}, on a map` },
    description: `Recent changes on ${place}'s development and capital project pages, pinned to the street they affect, with what's coming up on the next agendas.`,
  };
}

const DOCKET_DAYS = 21;
const NEXT_DAYS = 90;

// The home page is the map: every recent change on a City project page,
// numbered, with the feed beside it, under a band with the next agendas and
// the question box. The briefing lives at /briefing. A jurisdiction whose
// project pages have no change feed (the County) opens on the briefing.
export default async function Home() {
  const j = await getJurisdiction();
  if (!j.features.project_changes) return <Briefing />;
  const today = localDay(new Date());
  const [feed, upcoming] = await Promise.all([
    api.developmentChanges(90).catch(() => null as ProjectChangesResponse | null),
    api.upcoming().catch(() => [] as UpcomingEvent[]),
  ]);
  // tracked bodies only: those are the agendas CouncilHound reads
  let tracked = ahead(upcoming, today, DOCKET_DAYS).filter((e) => e.body).slice(0, 3);
  // over a holiday break nothing falls in the window: show the next ones
  // posted rather than an empty band (the County posts agendas a month out)
  if (!tracked.length) tracked = ahead(upcoming, today, NEXT_DAYS).filter((e) => e.body).slice(0, 2);
  const details = await Promise.all(tracked.map((e) => api.upcomingDetail(e.event_id).catch(() => null)));
  const docket = tracked.map((e, i) => docketEntry(e, details[i]));

  return (
    <div className="flex flex-col lg:h-[calc(100dvh-4rem)]">
      <HomeBand docket={docket} today={today} />
      <MapHome changes={feed?.changes ?? []} standing={feed?.standing ?? []} unavailable={feed === null} />
    </div>
  );
}
