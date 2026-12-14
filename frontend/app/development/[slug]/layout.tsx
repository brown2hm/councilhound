import Link from "next/link";
import { redirect } from "next/navigation";
import CompanionCases from "@/components/CompanionCases";
import LocatorMap from "@/components/LocatorMap";
import CouncilDecisionBadge from "@/components/CouncilDecisionBadge";
import ProjectTabs from "@/components/ProjectTabs";
import { getJurisdiction } from "@/lib/jurisdiction";
import { requireRecord } from "@/lib/not-found";
import { getProject } from "./project";

export const dynamic = "force-dynamic";

export async function generateMetadata({ params }: { params: { slug: string } }) {
  const [project, j] = await Promise.all([requireRecord(getProject(params.slug)), getJurisdiction()]);
  return {
    title: `${project.name} — ${j.identity.short_name} development project`,
    description: project.description ?? undefined,
  };
}

export default async function DevelopmentProjectLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: { slug: string };
}) {
  const [project, j] = await Promise.all([requireRecord(getProject(params.slug)), getJurisdiction()]);
  // a companion case (the County's FDP beside its RZ): the lead's page is the project's
  if (project.lead_slug) redirect(`/development/${project.lead_slug}`);

  const meta = [project.division, project.address]
    .filter(Boolean)
    .join(" · ");

  return (
    <div className="mx-auto max-w-[1180px] px-4 pb-16 pt-8 sm:px-8">
      <Link href="/topics?official=true" className="text-sm font-semibold text-muted hover:text-ink">
        ← Projects & topics
      </Link>
      <div className="mt-5 flex flex-col-reverse gap-6 pb-5 lg:flex-row lg:items-end lg:justify-between">
        <div className="min-w-0 flex-1">
          <div className="mb-2 text-[11px] font-semibold uppercase tracking-[1.5px] text-hound">
            {project.project_type ?? "Development project"}
          </div>
          <div className="mb-2 flex flex-wrap items-center gap-3">
            <h1 className="font-display text-[34px] font-medium leading-[1.1] tracking-[-0.4px] sm:text-[42px]">{project.name}</h1>
            {project.council_decision ? (
              <CouncilDecisionBadge decision={project.council_decision} cityStatus={project.official_status} />
            ) : (
              project.official_status && (
                <span className="rounded-full border border-hairline px-3 py-1 text-xs font-semibold text-body">
                  {project.official_status}
                </span>
              )
            )}
          </div>
          <p className="text-[13px] text-muted">
            {meta}
            {meta && " · "}
            {project.entity_slug && (
              <>
                <Link
                  href={`/topics/${project.entity_slug}`}
                  className="font-semibold underline underline-offset-2 hover:text-ink"
                >
                  topic history
                </Link>
                {" · "}
              </>
            )}
            <a
              href={project.detail_url}
              target="_blank"
              className="font-semibold underline underline-offset-2 hover:text-ink"
            >
              {j.identity.noun} record ↗
            </a>
            {project.lat !== null && project.entity_slug && (
              <>
                {" · "}
                <Link href={`/map?focus=${project.entity_slug}`} className="font-semibold underline underline-offset-2 hover:text-ink">
                  on the map
                </Link>
              </>
            )}
          </p>
          <CompanionCases cases={project.companions} className="mt-1.5" />
        </div>
        {(project.image_url || project.lat !== null) && (
          // what it looks like and where it is, side by side: the photo is the
          // city's own; the map is the home page's, tilted over the site
          <div className="flex w-full shrink-0 gap-3 sm:w-auto">
            {project.image_url && (
              // plain <img> since the host is external
              // eslint-disable-next-line @next/next/no-img-element
              <img
                src={project.image_url}
                alt={`${project.name}, as pictured in the ${j.identity.noun}'s project record`}
                className="aspect-[16/10] min-w-0 flex-1 rounded-md bg-card object-cover sm:w-[260px] sm:flex-none"
              />
            )}
            {project.lat !== null && project.lng !== null && (
              <LocatorMap
                lat={project.lat}
                lng={project.lng}
                label={project.name}
                kind={project.kind ?? (/^city/i.test(project.project_type ?? "") ? "city" : "private")}
                className={`aspect-[16/10] min-w-0 flex-1 sm:flex-none ${project.image_url ? "sm:w-[260px]" : "sm:w-[360px]"}`}
              />
            )}
          </div>
        )}
      </div>

      <ProjectTabs
        slug={project.slug}
        hasAnalysis={project.has_evaluation}
        hasDocuments={project.documents.length > 0}
        noAnalysisReason={project.no_analysis_reason}
      />
      {children}
    </div>
  );
}
