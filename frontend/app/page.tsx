import MapHome from "@/components/MapHome";
import { api, type ProjectChangesResponse } from "@/lib/api";

export const dynamic = "force-dynamic";

export const metadata = {
  title: { absolute: "CouncilHound — what changed in the City of Fairfax, on a map" },
  description:
    "Recent changes on the City of Fairfax's development and capital project pages, pinned to the street they affect.",
};

// The home page is the map: every recent change on a City project page,
// numbered, with the feed beside it. The briefing lives at /briefing.
export default async function Home() {
  let feed: ProjectChangesResponse | null = null;
  try {
    feed = await api.developmentChanges(90);
  } catch {
    feed = null; // the map still renders; the feed says the record is unavailable
  }
  return <MapHome changes={feed?.changes ?? []} unavailable={feed === null} />;
}
