import Link from "next/link";
import HashScroll from "@/components/HashScroll";
import Markdown from "@/components/Markdown";
import WikiTrustBadges from "@/components/WikiTrust";
import { formatDate, type CityProjectOfficial, type ImpactMetric, type ProjectWiki } from "@/lib/api";
import { jurisdiction, getJurisdiction, publisherName } from "@/lib/jurisdiction";
import { requireRecord } from "@/lib/not-found";
import { foldHistory, metricsByKey, newestFirst, resolveBody, stripSection, WIKI_PAGE_LABELS } from "@/lib/wiki";
import { getEvaluation, getProject, getWiki } from "./project";

export const dynamic = "force-dynamic";

export async function generateMetadata({ params }: { params: { slug: string } }) {
  const project = await requireRecord(getProject(params.slug));
  let description = project.description ?? undefined;
  if (project.has_wiki) {
    try {
      const wiki = await getWiki(params.slug);
      description =
        wiki.pages.find((p) => p.page === "overview")?.description ?? description;
    } catch {
      // fall back to the city description
    }
  }
  return {
    title: project.has_wiki
      ? `${project.name} — project wiki`
      : `${project.name} — development project`,
    description: description && description.length > 300
      ? `${description.slice(0, 297)}...`
      : description,
  };
}

/** The city's own record, kept apart from the AI-curated wiki so a reader
 * can tell what the city published from what CouncilHound synthesized. */
function CityRecord({ project }: { project: CityProjectOfficial }) {
  const id = jurisdiction()?.identity;
  const noun = id?.noun ?? "city";
  const Noun = noun.charAt(0).toUpperCase() + noun.slice(1);
  const rows: [string, React.ReactNode][] = [];
  if (project.official_status) rows.push([`${Noun} status`, project.official_status]);
  if (project.address) rows.push(["Location", project.address]);
  if (project.applicant) rows.push(["Applicant", project.applicant]);
  if (project.planner_name)
    rows.push([
      `${Noun} planner`,
      project.planner_email ? (
        <a href={`mailto:${project.planner_email}`} className="underline underline-offset-2 hover:text-ink">
          {project.planner_name}
        </a>
      ) : (
        project.planner_name
      ),
    ]);
  if (project.documents.length)
    rows.push([
      "Filings",
      <Link key="docs" href={`/development/${project.slug}/documents`} className="underline underline-offset-2 hover:text-ink">
        {project.documents.length} document{project.documents.length === 1 ? "" : "s"}
      </Link>,
    ]);
  return (
    <aside className="text-[13px] lg:sticky lg:top-24">
      <h2 className="border-b-2 border-ink pb-1.5 text-[11px] font-semibold uppercase tracking-[1.5px] text-muted">
        From the {noun}&apos;s record
      </h2>
      <dl className="divide-y divide-hairline">
        {rows.map(([k, v]) => (
          <div key={k} className="py-2.5">
            <dt className="text-[11px] font-semibold uppercase tracking-[0.8px] text-muted">{k}</dt>
            <dd className="mt-0.5 leading-snug text-body">{v}</dd>
          </div>
        ))}
      </dl>
      <p className="border-t border-hairline pt-2.5 text-[12px] leading-snug text-muted">
        Published by {publisherName(id?.short_name ?? "City of Fairfax")}
        {project.synced_at && <>, read {formatDate(project.synced_at.slice(0, 10))}</>}.{" "}
        <a href={project.detail_url} target="_blank" className="font-semibold underline underline-offset-2 hover:text-ink">
          Open the {noun} page ↗
        </a>
      </p>
    </aside>
  );
}

export default async function DevelopmentWikiPage({
  params,
}: {
  params: { slug: string };
}) {
  const [project, j] = await Promise.all([requireRecord(getProject(params.slug)), getJurisdiction()]);

  // the wiki carries the narrative; the evaluation is fetched only so
  // {{metric:...}} markers resolve to live figures
  let wiki: ProjectWiki | null = null;
  let metrics = new Map<string, ImpactMetric>();
  const [wikiResult, evalResult] = await Promise.allSettled([
    project.has_wiki ? getWiki(params.slug) : Promise.reject(new Error("no wiki")),
    project.has_evaluation
      ? getEvaluation(params.slug)
      : Promise.reject(new Error("no evaluation")),
  ]);
  if (wikiResult.status === "fulfilled") wiki = wikiResult.value;
  if (evalResult.status === "fulfilled") metrics = metricsByKey(evalResult.value.metrics);

  // documents.md lives on its own tab; everything else renders inline
  const pages = wiki ? wiki.pages.filter((p) => p.page !== "documents") : [];
  const pageHrefs = { documents: `/development/${params.slug}/documents` };

  if (!wiki) {
    // ~half the official directory has no wiki bundle yet — show the city's
    // own record instead of a dead end
    return (
      <div className="grid gap-10 lg:grid-cols-[minmax(0,1fr)_260px]">
      <div className="max-w-[720px]">
        <p className="mb-6 border-l-2 border-ochre pl-4 text-[14px] leading-[1.55] text-muted">
          No wiki yet for this project — it gets one once {j.identity.activity_noun} meetings pick
          it up. Until then, this is the {j.identity.noun}&apos;s own description.
        </p>
        {project.description && (
          <p className="mb-4 text-[15px] leading-[1.65] text-body">{project.description}</p>
        )}
        {project.requests && (
          <p className="mb-4 text-[15px] leading-[1.65] text-body">
            <span className="font-semibold">Requests:</span> {project.requests}
          </p>
        )}
      </div>
      <CityRecord project={project} />
      </div>
    );
  }

  return (
    <div className="grid gap-10 lg:grid-cols-[minmax(0,1fr)_260px]">
    <div className="min-w-0 max-w-[760px]">
      <HashScroll />
      <p className="mb-4 text-[13px] leading-relaxed text-muted">
        CouncilHound&apos;s wiki for this project, written by AI from council
        meetings and official records and updated as new meetings land.
        {wiki.pushed_at && ` Last synced ${formatDate(wiki.pushed_at.slice(0, 10))}.`}
      </p>

      {/* stays under the header, so a long record can be crossed in one click */}
      <nav aria-label="On this page" className="sticky top-16 z-[5] -mx-1 mb-8 flex flex-wrap gap-x-4 gap-y-1 border-b border-hairline-soft bg-canvas/95 px-1 py-2.5 text-[13px] font-semibold backdrop-blur-sm">
        {pages.map((p) => (
          <a
            key={p.page}
            href={`#${p.page}`}
            className="text-muted underline decoration-hairline underline-offset-4 hover:text-ink hover:decoration-forest"
          >
            {WIKI_PAGE_LABELS[p.page] ?? p.title}
          </a>
        ))}
      </nav>

      {pages.map((p) => {
        const resolve = (body: string) => resolveBody(body, metrics, wiki.entity_slug, params.slug, "", pageHrefs);
        // a long history opens on the latest meetings; the rest folds away
        const history = p.page === "history" ? foldHistory(newestFirst(p.body)) : null;
        return (
          <section key={p.page} id={p.page} className="mb-10 scroll-mt-32 border-t-2 border-ink pt-3">
            <div className="mb-1 flex flex-wrap items-baseline justify-between gap-2">
              <h2 className="font-display text-[24px] font-medium tracking-[-0.2px]">
                {WIKI_PAGE_LABELS[p.page] ?? p.title}
              </h2>
              {p.timestamp && (
                <span className="text-[12px] text-muted">
                  through {formatDate(String(p.timestamp).slice(0, 10))}
                </span>
              )}
            </div>
            <div className="mb-3">
              <WikiTrustBadges trust={p.trust} />
            </div>
            <div className="text-[15px] leading-[1.65] text-body">
              <Markdown>
                {resolve(history ? history.head : p.page === "overview" ? stripSection(p.body, "In this wiki") : p.body)}
              </Markdown>
              {history && history.count > 0 && (
                <details className="group mt-5 border-t border-hairline pt-3">
                  <summary className="flex min-h-[40px] cursor-pointer list-none items-center gap-2 text-[14px] font-semibold text-ink [&::-webkit-details-marker]:hidden">
                    <span aria-hidden="true" className="inline-block transition-transform group-open:rotate-90">›</span>
                    <span className="group-open:hidden">
                      Show {history.count} earlier meeting{history.count === 1 ? "" : "s"}
                      {history.since && `, back to ${history.since}`}
                    </span>
                    <span className="hidden group-open:inline">Earlier meetings</span>
                  </summary>
                  <div className="mt-3">
                    <Markdown>{resolve(history.rest)}</Markdown>
                  </div>
                </details>
              )}
            </div>
          </section>
        );
      })}

      {project.has_evaluation && (
        <p className="mb-8">
          <Link
            href={`/development/${params.slug}/analysis`}
            className="rounded-full bg-forest px-4 py-2 text-sm font-semibold text-canvas hover:bg-forest-deep"
          >
            Full impact analysis →
          </Link>
        </p>
      )}

      {wiki.log && (
        <details className="mb-8 border-y border-hairline py-4">
          <summary className="cursor-pointer text-[14px] font-semibold">
            Page history
          </summary>
          <div className="mt-3 text-[13px] leading-[1.6]">
            <Markdown>{wiki.log}</Markdown>
          </div>
        </details>
      )}

      <p className="text-[12px] text-muted">
        Impact figures shown on this page resolve live from the current
        evaluation — wiki text never carries stale numbers.
      </p>
    </div>
    <CityRecord project={project} />
    </div>
  );
}
