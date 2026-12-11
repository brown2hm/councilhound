"""Plain-English titles for case-numbered projects (the County's zoning cases).

A case is named by its number ("SE-2026-PR-00039") because that is how
agendas and meetings refer to it, so topic links need it. On the map feed a
reader wants to know what it is: "Child care center for up to 30 children".
Claude writes one short title per case from its type, description and
applicant, and the title is rewritten only when those change.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os

from sqlalchemy import select
from sqlalchemy.orm import Session
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from councilhound.config import ANTHROPIC_API_KEY, JURISDICTION
from councilhound.db.models import CityProject

log = logging.getLogger(__name__)

MODEL = os.environ.get("CLAUDE_TITLE_MODEL", "claude-haiku-5-5")
BATCH = 40
MAX_TITLE = 70

SYSTEM = (
    "You write short, plain-English titles for local land-use cases so residents can tell at a glance "
    "what each one is. Each title: at most 8 words, sentence case, no case number, no applicant name, "
    "no zoning-district codes (say 'townhouses', not 'PDH-20') unless nothing else describes it. Lead with "
    "what would be built or allowed: 'Child care center for up to 30 children', '93 townhouses near "
    "Lincoln Park', 'Drive-through bank ATM'. When the description is only procedural (an amendment, a "
    "deletion of land area), say what it changes in plain words. Never invent details that are not given."
)

TOOL = {
    "name": "record_titles",
    "description": "Record one title per case, by its id.",
    "input_schema": {
        "type": "object",
        "properties": {
            "titles": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"id": {"type": "integer"}, "title": {"type": "string"}},
                    "required": ["id", "title"],
                },
            }
        },
        "required": ["titles"],
    },
}


def title_key(row: CityProject) -> str:
    """What a title is written from: a change to any of it rewrites the title."""
    basis = "\x1f".join(x or "" for x in (row.project_type, row.description, row.applicant))
    return hashlib.sha1(basis.encode()).hexdigest()[:16]


def _needs_retry(exc: BaseException) -> bool:
    import anthropic

    if isinstance(exc, anthropic.APIConnectionError):
        return True
    if isinstance(exc, anthropic.APIStatusError):
        return exc.status_code in (429, 500, 502, 503, 529)
    return False


@retry(retry=retry_if_exception(_needs_retry), stop=stop_after_attempt(4),
       wait=wait_exponential(multiplier=5, max=60), reraise=True)
def _ask(cases: list[dict]) -> dict[int, str]:
    import anthropic

    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    response = client.messages.create(
        model=MODEL,
        max_tokens=4000,
        system=SYSTEM,
        tools=[TOOL],
        tool_choice={"type": "tool", "name": "record_titles"},
        messages=[{"role": "user", "content": (
            f"Cases in {JURISDICTION.name}:\n{json.dumps(cases, ensure_ascii=False, indent=1)}")}],
    )
    for block in response.content:
        if block.type == "tool_use":
            return {int(t["id"]): t["title"] for t in block.input.get("titles", []) if t.get("title")}
    raise ValueError("no tool_use block in response")


def _clean(title: str) -> str | None:
    title = " ".join(title.split()).strip(" .\"'")
    if not title:
        return None
    if len(title) > MAX_TITLE:
        title = title[:MAX_TITLE].rsplit(" ", 1)[0] + "…"
    return title[0].upper() + title[1:]


def write_titles(session: Session, ask=_ask, limit: int | None = None,
                 skip_prefixes: tuple[str, ...] = ()) -> dict:
    """Title every project whose basis changed since its title was written.
    A project with no description keeps no title (the feed shows its name),
    and so does one whose slug starts with a skipped prefix (a layer whose
    projects already have names, like the County's road projects)."""
    rows = [r for r in session.scalars(select(CityProject).order_by(CityProject.id))
            if r.description and r.short_title_key != title_key(r)
            and not r.external_slug.startswith(skip_prefixes)]
    if limit:
        rows = rows[:limit]
    written = failed = 0
    for i in range(0, len(rows), BATCH):
        chunk = rows[i:i + BATCH]
        cases = [{"id": r.id, "type": r.project_type, "description": r.description[:1200],
                  "applicant": r.applicant} for r in chunk]
        try:
            titles = ask(cases)
        except Exception as exc:  # one bad batch should not stop the rest
            log.warning("case-titles: batch failed: %s", exc)
            failed += len(chunk)
            continue
        for r in chunk:
            title = _clean(titles.get(r.id, ""))
            if title:
                r.short_title, r.short_title_key = title, title_key(r)
                written += 1
            else:
                failed += 1
        session.commit()
    totals = {"pending": len(rows), "written": written, "failed": failed}
    log.info("case-titles: %s", totals)
    return totals
