"""Pydantic schemas for the impact-analysis subsystem (DevImpact brief §5).

Import discipline: this module may import only pydantic + stdlib. The API
service imports it (via councilhound.impact.schemas) to type responses, and
the API image does not install the geo stack. Keep it light.

Two invariants the rest of the subsystem builds on:
- every MetricValue carries provenance and, where an assumption was applied,
  the Assumption's key — numbers are traceable or they don't ship;
- Assumption low/high bounds are REQUIRED, so sensitivity propagation is
  never optional.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field, model_validator

ModuleName = Literal["economic", "fiscal", "bike_lane", "trail",
                     "connectivity", "environmental", "comparables"]

Confidence = Literal["high", "medium", "low"]


class Provenance(BaseModel):
    source_name: str  # e.g. "Census ACS 5-yr 2023, table B25010"
    url: str
    vintage: str  # data year / release version / fiscal year
    retrieved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    notes: str | None = None


class Assumption(BaseModel):
    key: str  # e.g. "avg_household_size"
    value: float
    low: float  # sensitivity bounds — required by design
    high: float
    basis: Provenance | str  # dataset it came from, or a citation string
    rationale: str

    @model_validator(mode="after")
    def _ordered(self) -> "Assumption":
        if not (self.low <= self.value <= self.high):
            raise ValueError(f"assumption {self.key}: expected low <= value <= high")
        return self


class CorridorSpec(BaseModel):
    """Present only for street/multimodal and linear park projects."""
    length_ft: float | None = None
    facilities: list[str] = Field(default_factory=list)  # e.g. "protected bike lane"
    street_name: str | None = None
    from_street: str | None = None
    to_street: str | None = None


class ExistingConditions(BaseModel):
    use: str | None = None
    sqft: float | None = None
    units: int | None = None
    assessed_value: float | None = None
    jobs_estimate: float | None = None
    # True when the site paid no real estate tax before the project (a
    # church, a school, public land): the starting tax is then zero, whatever
    # the assessment roll shows today.
    tax_exempt: bool | None = None


class ProposedProgram(BaseModel):
    units: int | None = None
    retail_sqft: float | None = None
    office_sqft: float | None = None
    stories: int | None = None
    acres: float | None = None
    parking_spaces: int | None = None
    affordable_units: int | None = None
    # how many of `units` are townhouses (the rest are flats: apartments or
    # condominiums by tenure). Townhouses assess higher, house larger
    # households and generate about three times the students per unit.
    townhouse_units: int | None = None
    # for-sale condos assess several times an apartment building's per-unit
    # value and carry different household size/occupancy/school yield; None
    # means the documents never said, and consumers use rental defaults.
    tenure: Literal["for_sale", "rental", "mixed", "unknown"] | None = None
    corridor: CorridorSpec | None = None


class ExternalEstimate(BaseModel):
    """A fiscal estimate somebody else published for this project — the
    applicant's fiscal impact analysis or the city staff report.

    These are recorded, never averaged into our own numbers: the point is to
    show the reader where an independent estimate lands relative to ours and
    let them weigh the methods. Every figure needs a verbatim quote.
    """
    source: str  # document label it came from
    kind: Literal["applicant_fia", "staff_report", "other"]
    net_annual_low: float | None = None
    net_annual_high: float | None = None
    revenue_total: float | None = None
    expenditure_total: float | None = None
    assessed_value: float | None = None
    construction_cost: float | None = None
    fy: str | None = None
    quote: str | None = None
    url: str | None = None


class AssumptionOverride(BaseModel):
    """A human's replacement for a module's default assumption, set in the
    spec YAML at confirm time. The escape hatch for cases where the reviewer
    has better information than the pipeline's screening defaults (e.g. an
    applicant's per-unit condo values that comps can't see)."""
    value: float
    low: float
    high: float
    rationale: str | None = None

    @model_validator(mode="after")
    def _ordered(self) -> "AssumptionOverride":
        if not (self.low <= self.value <= self.high):
            raise ValueError("assumption override: expected low <= value <= high")
        return self


class ProjectSpec(BaseModel):
    name: str
    jurisdiction: str  # "fairfax_city_va"
    city_project_slug: str  # CityProject.external_slug this spec was built from
    source_url: str
    project_type: Literal[
        "residential", "mixed_use", "commercial", "street_multimodal", "park", "other"
    ]
    status: str
    parcels: list[str] = Field(default_factory=list)  # parcel PINs; may be empty pre-resolution
    # PINs as the documents stated them, firewall-verified, kept even when
    # resolution fell through to the address rung. Without this, a failed
    # match is unrecoverable without re-running extraction.
    document_pins: list[str] = Field(default_factory=list)
    geometry: dict | None = None  # GeoJSON geometry (site polygon or corridor line), EPSG:4326
    existing: ExistingConditions = Field(default_factory=ExistingConditions)
    proposed: ProposedProgram = Field(default_factory=ProposedProgram)
    extraction_confidence: dict[str, Confidence] = Field(default_factory=dict)
    extraction_quotes: dict[str, str] = Field(default_factory=dict)  # field -> verbatim ≤15 words
    extraction_notes: list[str] = Field(default_factory=list)  # e.g. document conflicts
    documents: list[Provenance] = Field(default_factory=list)
    # Assumption.key -> human replacement, applied by every module's
    # _assumptions(). Survives re-resolution; reviewed at the confirm gate.
    assumption_overrides: dict[str, AssumptionOverride] = Field(default_factory=dict)
    # applicant/staff fiscal estimates, for benchmarking against our own
    external_estimates: list[ExternalEstimate] = Field(default_factory=list)


class AdjustTerm(BaseModel):
    """One power-law term of a metric's exact dependence on assumptions:
    contributes value x prod((a_k / a_k_baseline) ** exps[k]) to the metric
    when assumption centrals are adjusted. Terms exist only for assumptions
    the metric depends on multiplicatively (or by a fixed power, e.g. Engel
    elasticities); network-model parameters (Huff shape) never appear —
    changing those requires a full re-run."""
    value: float
    exps: dict[str, float] = Field(default_factory=dict)  # Assumption.key -> exponent
    # what this piece IS ("Personal property tax", "School cost"), for the
    # signed composition ledger on the report page. The exps say what
    # rescales a term; without a label the reader can't tell what it is.
    # Optional: terms published before labels existed simply have none.
    label: str | None = None


class MetricValue(BaseModel):
    name: str
    value: float
    unit: str
    low: float | None = None  # from propagating Assumption bounds
    high: float | None = None
    provenance: list[Provenance]
    assumptions: list[str] = Field(default_factory=list)  # Assumption.key references
    method: str  # one-line formula/method description
    headline: bool = False  # surfaced as a stat tile on the report page
    # exact recompute model for the interactive assumptions page; None means
    # the metric is not client-adjustable
    adjust: list[AdjustTerm] | None = None


class ModuleResult(BaseModel):
    module: ModuleName
    metrics: list[MetricValue]
    # labels of entries in ProjectEvaluation.map_layers this module produced
    map_layer_labels: list[str] = Field(default_factory=list)
    narrative_notes: list[str] = Field(default_factory=list)  # deterministic caveats
    assumptions: list[Assumption] = Field(default_factory=list)


class EvaluationBundle(BaseModel):
    """The full artifact of a run — what evaluate.py persists and audits."""
    spec: ProjectSpec
    results: list[ModuleResult] = Field(default_factory=list)
    map_layers: dict[str, dict] = Field(default_factory=dict)  # label -> GeoJSON FeatureCollection
    report_markdown: str | None = None

    def all_assumptions(self) -> list[Assumption]:
        """Deduped by key; first occurrence wins (modules share defaults)."""
        seen: dict[str, Assumption] = {}
        for result in self.results:
            for assumption in result.assumptions:
                seen.setdefault(assumption.key, assumption)
        return list(seen.values())

    def all_sources(self) -> list[Provenance]:
        """Deduped by (source_name, vintage) across spec documents and metrics."""
        seen: dict[tuple[str, str], Provenance] = {}
        for doc in self.spec.documents:
            seen.setdefault((doc.source_name, doc.vintage), doc)
        for result in self.results:
            for metric in result.metrics:
                for p in metric.provenance:
                    seen.setdefault((p.source_name, p.vintage), p)
        return list(seen.values())

    def all_metrics(self) -> list[MetricValue]:
        return [m for r in self.results for m in r.metrics]
