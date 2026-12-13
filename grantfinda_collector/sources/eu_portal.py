"""EU Funding & Tenders portal public search API (calls for proposals, open or forthcoming).

Keeps only calls where Nigerian or African organisations can take part: calls under the
external-action programme (NDICI-Global Europe), and calls whose text targets Africa,
sub-Saharan Africa, Nigeria, or low- and middle-income / third countries."""

from __future__ import annotations

import json
import logging
import re
from datetime import date
from typing import Optional

from ..models import AFRICA_ISO2, SUB_SAHARAN_ISO2, RawItem, sha256
from ..rules import parse_iso_date
from ..textutil import html_to_text
from .base import SourceContext

log = logging.getLogger(__name__)

SEARCH_URL = "https://api.tech.ec.europa.eu/search-api/prod/rest/search"
TOPIC_URL = "https://ec.europa.eu/info/funding-tenders/opportunities/portal/screen/opportunities/topic-details/{id}"
STATUS_FORTHCOMING = "31094501"
STATUS_OPEN = "31094502"

# frameworkProgramme ids seen in the API
PROGRAMMES = {
    "43108390": "Horizon Europe",
    "43353764": "Erasmus+",
    "45876777": "NDICI-Global Europe",
    "43152860": "Digital Europe Programme",
    "43251567": "Creative Europe",
    "43252405": "LIFE Programme",
}
ALWAYS_THIRD_COUNTRY = {"45876777"}  # NDICI-Global Europe: EU external action

_AFRICA = re.compile(r"\bafrica|african union|\bAU-EU\b|\bEU-AU\b|nigeri|sub-saharan|\bSSA\b|intra-acp|\bACP\b", re.I)
# Strong signals only: "third countries" and "international cooperation" appear as boilerplate in most topics.
_LMIC = re.compile(
    r"low[- ] and middle[- ]income countr|\bLMICs?\b|developing countries|global gateway|global south|"
    r"international (?:co-?operation|partnership) with (?:africa|african|low|developing)",
    re.I,
)
_EU_ONLY = re.compile(r"(?:only|exclusively) (?:legal )?entities (?:established )?in (?:the )?(?:eu )?member states|eu member states only", re.I)


def _first(meta: dict, key: str) -> Optional[str]:
    v = meta.get(key)
    if isinstance(v, list):
        return v[0] if v else None
    return v


def _all(meta: dict, key: str) -> list:
    v = meta.get(key)
    return v if isinstance(v, list) else ([v] if v else [])


def next_deadline(values: list[str], today: date) -> Optional[str]:
    dates = sorted({d for d in (parse_iso_date(v) for v in values) if d})
    upcoming = [d for d in dates if d >= today.isoformat()]
    if upcoming:
        return upcoming[0]
    return dates[-1] if dates else None


def parse_budget(meta: dict) -> dict:
    """Per-grant contribution range from budgetOverview when stated; otherwise the total call budget as text."""
    raw = _first(meta, "budgetOverview")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    mins, maxs, total = [], [], 0.0
    for actions in (data.get("budgetTopicActionMap") or {}).values():
        for a in actions or []:
            if a.get("minContribution"):
                mins.append(float(a["minContribution"]))
            if a.get("maxContribution"):
                maxs.append(float(a["maxContribution"]))
            for v in (a.get("budgetYearMap") or {}).values():
                try:
                    total += float(v)
                except (TypeError, ValueError):
                    pass
    if maxs:
        lo, hi = (min(mins) if mins else None), max(maxs)
        text = f"€{lo:,.0f} – €{hi:,.0f} per project" if lo and lo != hi else f"Up to €{hi:,.0f} per project"
        return {"amount_min": lo, "amount_max": hi, "currency": "EUR", "amount_text": text}
    if total:
        return {"amount_min": None, "amount_max": None, "currency": "EUR", "amount_text": f"Total call budget €{total:,.0f}"}
    return {}


# Region-specific topics (e.g. Erasmus+ capacity building) whose shared text lists every region.
_OTHER_REGION = re.compile(
    r"western balkans|latin america|caribbean|neighbourhood (?:east|south)|south mediterranean|\basia\b|central asia|middle east|pacific|"
    r"gulf region|eastern partnership|ukraine|\bindia\b|\bchina\b|\bjapan\b",
    re.I,
)


def eligibility(meta: dict, text: str, title: str = "") -> tuple[bool, dict]:
    programme = _first(meta, "frameworkProgramme") or ""
    if _OTHER_REGION.search(title) and not _AFRICA.search(title):
        return False, {}
    tags = " ".join(_all(meta, "tags") + _all(meta, "keywords"))
    blob = f"{text}\n{tags}"
    if _EU_ONLY.search(blob):
        return False, {}
    africa = bool(_AFRICA.search(blob))
    if programme in ALWAYS_THIRD_COUNTRY or africa or _LMIC.search(blob):
        if re.search(r"sub-saharan|\bSSA\b", blob, re.I):
            countries, scope = list(SUB_SAHARAN_ISO2), "africa"
        elif africa:
            countries, scope = list(AFRICA_ISO2), "africa"
        else:
            countries, scope = ["ALL"], "global"
        return True, {"eligible_countries": countries, "scope": scope, "nigerians_eligible": True}
    return False, {}


def build_raw(source_name: str, result: dict, today: date) -> RawItem:
    meta = result.get("metadata") or {}
    identifier = _first(meta, "identifier") or result.get("reference") or ""
    call_type = _first(meta, "type") or ""
    # Cascade (type 8) calls are published by third parties: their own title is callTitle.
    title = html_to_text((_first(meta, "callTitle") if call_type == "8" else _first(meta, "title")) or result.get("summary") or identifier)
    url = _first(meta, "url") or result.get("url") or TOPIC_URL.format(id=identifier)
    description = html_to_text(_first(meta, "descriptionByte") or _first(meta, "description") or "")
    conditions = html_to_text(_first(meta, "topicConditions") or "")
    programme_id = _first(meta, "frameworkProgramme") or ""
    programme = PROGRAMMES.get(programme_id, "EU programme")
    text = "\n".join(
        filter(
            None,
            [
                f"Programme: {programme}",
                f"Call: {_first(meta, 'callIdentifier') or ''}",
                f"Type of action: {', '.join(_all(meta, 'typesOfAction'))}" if meta.get("typesOfAction") else "",
                f"Tags: {', '.join(_all(meta, 'tags'))}" if meta.get("tags") else "",
                description,
                conditions[:2000],
            ],
        )
    )
    rid = "eu-" + re.sub(r"[^A-Za-z0-9._-]+", "-", identifier)[:80]
    content_hash = sha256(json.dumps(
        {k: meta.get(k) for k in ("identifier", "title", "callTitle", "status", "deadlineDate", "startDate", "budgetOverview", "descriptionByte", "description")},
        sort_keys=True, ensure_ascii=False,
    ))
    raw = RawItem(id=rid, source=source_name, source_kind="api", source_url=url, title=title, text=text, official_url=url, content_hash=content_hash)
    ok, elig = eligibility(meta, f"{title}\n{text}", title)
    if not ok:
        raw.drop_reason = "no participation route for Nigerian/African organisations"
        return raw
    deadline = next_deadline(_all(meta, "deadlineDate"), today)
    status = _first(meta, "status")
    how = "Apply through the EU Funding & Tenders portal"
    if status == STATUS_FORTHCOMING:
        how = "Forthcoming call: submission opens later on the EU Funding & Tenders portal"
    if call_type == "8":
        how = "Cascade-funding call run by an EU-funded project; see the portal page for the organiser's application link"
    hard = {"title": title, "funder": f"European Commission ({programme})", "deadline": deadline, "official_url": url, "how_to_apply": how + "."}
    hard.update(elig)
    hard.update({k: v for k, v in parse_budget(meta).items() if v is not None})
    raw.hard = hard
    ta = " ".join(_all(meta, "typesOfAction")).lower()
    otype = "prize" if "prize" in ta else ("fellowship" if re.search(r"fellowship|msca|mobility", f"{title} {ta}", re.I) else "grant")
    raw.soft = {"opportunity_type": otype, "funding_model": "non_dilutive", "applicant_types": ["researcher", "ngo", "sme"]}
    raw.posted_at = parse_iso_date(_first(meta, "startDate"))
    return raw


def search(ctx: SourceContext, text: str, types: list[str], page: int, page_size: int) -> dict:
    query = {"bool": {"must": [{"terms": {"type": types}}, {"terms": {"status": [STATUS_FORTHCOMING, STATUS_OPEN]}}]}}
    files = {
        "query": ("blob", json.dumps(query), "application/json"),
        "languages": ("blob", json.dumps(["en"]), "application/json"),
        "sort": ("blob", json.dumps({"field": "sortStatus", "order": "ASC"}), "application/json"),
    }
    params = {"apiKey": "SEDIA", "text": text, "pageSize": page_size, "pageNumber": page}
    # Documented public API: robots.txt (which governs crawling web pages) does not apply; delays and retries do.
    return ctx.fetcher.post(SEARCH_URL, params=params, files=files, check_robots=False).json()


def collect(source: dict, ctx: SourceContext) -> list[RawItem]:
    opts = source.get("options") or {}
    queries = opts.get("queries") or ["Africa"]
    types = [str(t) for t in opts.get("types", ["1", "2", "8"])]
    page_size = int(opts.get("page_size", 50))
    max_pages = int(opts.get("max_pages_per_query", 2))
    max_items = int(opts.get("max_items", 150))
    results: dict[str, dict] = {}
    for q in queries:
        for page in range(1, max_pages + 1):
            try:
                data = search(ctx, q, types, page, page_size)
            except Exception as exc:
                log.warning("EU search %r page %d failed: %s", q, page, exc)
                break
            batch = data.get("results") or []
            for r in batch:
                ident = _first(r.get("metadata") or {}, "identifier") or r.get("reference")
                if ident:
                    results.setdefault(ident, r)
            if len(batch) < page_size:
                break
    out = []
    for ident in sorted(results)[:max_items]:
        raw = build_raw(source["name"], results[ident], ctx.today)
        if ctx.is_known(raw.id, raw.content_hash):
            raw = RawItem(id=raw.id, source=raw.source, source_kind="api", source_url=raw.source_url, content_hash=raw.content_hash, unchanged=True)
        out.append(raw)
    return out
