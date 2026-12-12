"""The API's view of the jurisdiction config: what the front end needs to
render one jurisdiction (name, bodies, map defaults, features) without any
of it baked into the web image."""
import functools
import os

from councilhound.bodies import REGISTRY
from councilhound.config import JURISDICTION
from councilhound.jurisdiction import JurisdictionConfig, available


def _site_overrides() -> dict[str, str]:
    """JURISDICTION_SITES="fairfax_city_va=http://localhost:3000,..." points
    the switcher at local dev servers instead of the production hosts."""
    out = {}
    for pair in os.environ.get("JURISDICTION_SITES", "").split(","):
        slug, _, url = pair.partition("=")
        if slug.strip() and url.strip():
            out[slug.strip()] = url.strip().rstrip("/")
    return out


@functools.lru_cache(maxsize=1)
def siblings() -> list[dict]:
    """Every jurisdiction CouncilHound serves, one site each, for the
    header's switcher: this one plus the others checked in beside it."""
    overrides = _site_overrides()
    out = []
    for slug in available():
        cfg = JURISDICTION if slug == JURISDICTION.slug else JurisdictionConfig.load(slug)
        out.append({"slug": slug, "short_name": cfg.identity.short_name,
                    "state_abbr": cfg.identity.state_abbr,
                    "site_base_url": overrides.get(slug, cfg.site.site_base_url.rstrip("/")),
                    "current": slug == JURISDICTION.slug})
    return out


def public_payload(cfg: JurisdictionConfig = JURISDICTION) -> dict:
    ident, site, disp = cfg.identity, cfg.site, cfg.display
    def roles(b) -> list[str]:
        return [r.title for r in b.roster.roles.values()] if b.roster else []
    bodies = [
        {"key": b.key, "label": b.label, "short": b.short, "color": b.color,
         "hot": b.hot, "recommends": b.recommends, "recorded": b.recorded, "roles": roles(b)}
        for b in REGISTRY.bodies.values()
    ] if cfg is JURISDICTION else [
        {"key": b.key, "label": b.label, "short": b.short, "color": b.color or 0,
         "hot": b.hot, "recommends": b.recommends, "recorded": b.recorded, "roles": roles(b)}
        for b in cfg.bodies
    ]
    return {
        "slug": cfg.slug,
        "name": cfg.name,
        "identity": {
            "short_name": ident.short_name, "noun": ident.noun,
            "state_abbr": ident.state_abbr, "timezone": ident.timezone,
            "legislative_body_label": ident.legislative_body_label,
            "record_phrase": ident.record_phrase, "activity_noun": ident.activity_noun,
        },
        "site": {"site_base_url": site.site_base_url, "api_base_url": site.api_base_url},
        "bodies": bodies,
        "display": {
            "map_center": disp.map_center, "map_zoom": disp.map_zoom,
            "map_bounds": disp.map_bounds, "nearby_radii_m": disp.nearby_radii_m,
            "example_address": disp.example_address,
            "address_strip_regex": disp.address_strip_regex,
            "ask_suggestions": disp.ask_suggestions,
            "ask_suggestion_labels": disp.ask_suggestion_labels, "ask_placeholder": disp.ask_placeholder,
            "map_feed": disp.map_feed,
            "boilerplate_terms": disp.boilerplate_terms,
            "glossary_overrides": disp.glossary_overrides,
        },
        "siblings": siblings() if cfg is JURISDICTION else [],
        "features": {"impact": cfg.features.impact, "projects": cfg.features.projects,
                     "election": cfg.features.election,
                     "project_changes": cfg.features.project_changes},
        # the district map and lookup (/districts) exist when set
        "districts": ({"label": cfg.districts.label, "source": cfg.districts.source}
                      if cfg.districts else None),
    }
