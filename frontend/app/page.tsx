import HomeBand, { type StripVariant } from "@/components/HomeBand";
import MapHome from "@/components/MapHome";
import { api, type ProjectChangesResponse, type UpcomingEvent } from "@/lib/api";
import { ahead, docketEntry, localDay } from "@/lib/docket";

export const dynamic = "force-dynamic";

export const metadata = {
  title: { absolute: "CouncilHound — what changed in the City of Fairfax, on a map" },
  description:
    "Recent changes on the City of Fairfax's development and capital project pages, pinned to the street they affect, with what's coming up on the next agendas.",
};

const DOCKET_DAYS = 21;

// The home page is the map: every recent change on a City project page,
// numbered, with the feed beside it, under a band with the next agendas and
// the question box. The briefing lives at /briefing.
// ?strip=a|b|c previews the design options for the band (draft, not linked)
const STRIPS: StripVariant[] = ["a", "b", "c"];

export default async function Home({ searchParams }: { searchParams: { strip?: string } }) {
  const strip = STRIPS.find((v) => v === searchParams?.strip) ?? "current";
  const today = localDay(new Date());
  const [feed, upcoming] = await Promise.all([
    api.developmentChanges(90).catch(() => null as ProjectChangesResponse | null),
    api.upcoming().catch(() => [] as UpcomingEvent[]),
  ]);
  // tracked bodies only: those are the agendas CouncilHound reads
  const tracked = ahead(upcoming, today, DOCKET_DAYS).filter((e) => e.body).slice(0, 3);
  const details = await Promise.all(tracked.map((e) => api.upcomingDetail(e.event_id).catch(() => null)));
  const docket = tracked.map((e, i) => docketEntry(e, details[i]));

  return (
    <div className="flex flex-col lg:h-[calc(100dvh-4rem)]">
      <HomeBand docket={docket} today={today} variant={strip} />
      <MapHome changes={feed?.changes ?? []} unavailable={feed === null} />
    </div>
  );
}
