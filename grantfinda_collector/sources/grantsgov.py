"""Grants.gov search2 + fetchOpportunity. Keeps only opportunities open to foreign/non-US applicants or unrestricted.

This product uses the Grants.gov API but is not endorsed or certified by the U.S. Department of Health and Human Services.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime
from typing import Optional

import pycountry

from ..models import RawItem, sha256
from ..textutil import html_to_text
from .base import SourceContext

log = logging.getLogger(__name__)

SEARCH_URL = "https://api.grants.gov/v1/api/search2"
DETAIL_URL = "https://api.grants.gov/v1/api/fetchOpportunity"
PUBLIC_URL = "https://www.grants.gov/search-results-detail/{id}"

UNRESTRICTED = "99"
# Grants.gov applicant type codes -> Grant Finda applicant types.
APPLICANT_MAP = {
    "00": "government", "01": "government", "02": "government", "04": "government", "05": "government",
    "07": "government", "08": "government", "06": "researcher", "20": "researcher", "11": "ngo", "12": "ngo",
    "13": "ngo", "21": "individual", "22": "sme", "23": "sme",
}

_FOREIGN_NEG = re.compile(
    r"(?:foreign|non-?u\.?s\.?|non-?domestic|international)[^.]{0,60}\b(?:are|is) not eligible|"
    r"not eligible[^.]{0,40}(?:foreign|non-?u\.?s\.?|non-?domestic)|"
    r"(?:foreign|non-?u\.?s\.?)[^.]{0,40}(?:may not|cannot|can not|will not be eligible|are ineligible|is ineligible)|"
    r"foreign (?:organi[sz]ations|entities|applicants|institutions|components)[^.]{0,30}not (?:allowed|permitted)",
    re.I,
)
_FOREIGN_POS = re.compile(
    r"(?:foreign|non-?u\.?s\.?|non-?domestic|international|overseas)[^.]{0,60}\b(?:are|is|also) (?:also )?eligible|"
    r"eligible[^.]{0,80}\b(?:foreign|non-?u\.?s\.?|non-?domestic|public international organi[sz]ations|"
    r"organi[sz]ations (?:based|located) (?:outside|abroad)|outside (?:of )?the united states)|"
    r"(?:foreign|non-?u\.?s\.?) (?:organi[sz]ations|entities|institutions|ngos|applicants|governments)|"
    r"public international organi[sz]ations|any country|nigeri|africa",
    re.I,
)
# e.g. NASA ROSES: non-U.S. organisations may join only "on a no-exchange-of-funds basis".
_NO_FUNDS = re.compile(r"no[- ]exchange[- ]of[- ]funds|(?:foreign|non-?u\.?s\.?)[^.]{0,80}(?:will not|shall not|cannot|may not) (?:be )?(?:funded|receive funding|receive funds)", re.I)
_US_ONLY = re.compile(
    r"\bu\.?s\.?[- ](?:based|public|private|citizens?|nationals?|institutions?|organi[sz]ations?|entities|non-?profits?|"
    r"higher education|colleges?|universities|states?|territories)|located in the united states|"
    r"(?:must|shall) be (?:a )?(?:u\.?s\.?|domestic|located in)|domestic (?:organi[sz]ations|entities|applicants) only|"
    r"\bstates?,? (?:and )?territories|native american|tribal",
    re.I,
)


_INTERNATIONAL = re.compile(
    r"\bafrica|nigeri|international|foreign|overseas|developing countr|low[- ] and middle[- ]income|\bLMICs?\b|global|worldwide|"
    r"partner countr|abroad|outside the united states|in-country|host countr",
    re.I,
)


def internationally_relevant(title: str, text: str) -> bool:
    """For items kept only because eligibility is 'unrestricted': is the call about work outside the US?"""
    return bool(_INTERNATIONAL.search(f"{title}\n{text}"))


def foreign_eligibility(applicant_types: list[str], description: str) -> tuple[bool, Optional[bool], str]:
    """Return (keep, nigerians_eligible, reason).

    Keep when the eligibility text explicitly admits foreign/non-US applicants, or when the
    opportunity is unrestricted (code 99) and nothing in the text limits it to US applicants."""
    desc = description or ""
    # "Non-U.S." contains "U.S."; remove foreign phrases before checking US-only wording.
    desc_wo_foreign = re.sub(r"non-?u\.?s\.?|non-?domestic", " ", desc, flags=re.I)
    if _FOREIGN_NEG.search(desc):
        return False, False, "foreign applicants excluded"
    if _NO_FUNDS.search(desc):
        return False, False, "foreign participants receive no funding"
    if _FOREIGN_POS.search(desc):
        return True, True, "foreign applicants eligible"
    if UNRESTRICTED in applicant_types:
        if _US_ONLY.search(desc_wo_foreign):
            return False, False, "unrestricted code but text limits to US applicants"
        return True, None, "unrestricted"
    return False, False, "eligibility limited to US applicant types"


def _iso3_to_iso2(code: str) -> Optional[str]:
    try:
        c = pycountry.countries.get(alpha_3=code.upper())
    except (KeyError, LookupError):
        return None
    return c.alpha_2 if c else None


_COUNTRY_NAMES = sorted(
    {c.name for c in pycountry.countries} | {getattr(c, "common_name", c.name) for c in pycountry.countries},
    key=len,
    reverse=True,
)
_COUNTRY_IN_TITLE = re.compile(r"\b(" + "|".join(re.escape(n) for n in _COUNTRY_NAMES) + r")\b")


def title_country(title: str) -> Optional[str]:
    """ISO2 of a country named in the title, e.g. 'Egypt Annual Program Statement' -> 'EG'."""
    m = _COUNTRY_IN_TITLE.search(title or "")
    if not m:
        return None
    try:
        return pycountry.countries.lookup(m.group(1)).alpha_2
    except LookupError:
        return None


def embassy_country(agency_code: str) -> Optional[str]:
    """US embassy programmes use agency codes like DOS-NGA (Nigeria) or DOS-ZWE (Zimbabwe)."""
    m = re.fullmatch(r"DOS-([A-Z]{3})", agency_code or "")
    return _iso3_to_iso2(m.group(1)) if m else None


def parse_mmddyyyy(value: str) -> Optional[date]:
    try:
        return datetime.strptime(value.strip(), "%m/%d/%Y").date() if value and value.strip() else None
    except ValueError:
        return None


def parse_datestr(value: Optional[str]) -> Optional[date]:
    """Grants.gov '2027-02-14-00-00-00' style strings."""
    if not value:
        return None
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", value)
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None
    except ValueError:
        return None


def _money(value) -> Optional[float]:
    try:
        v = float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
    # Grants.gov uses 0 for "not stated" and 2147483647 for "no limit".
    return v if 0 < v < 2_000_000_000 else None


def search(ctx: SourceContext, query: dict, rows: int) -> list[dict]:
    body = {"rows": rows, "oppStatuses": "forecasted|posted", **query}
    # Documented public API: robots.txt (which governs crawling web pages) does not apply; delays and retries do.
    resp = ctx.fetcher.post(SEARCH_URL, json=body, headers={"Content-Type": "application/json"}, check_robots=False)
    data = resp.json()
    if data.get("errorcode") not in (0, None):
        raise ValueError(f"Grants.gov search error: {data.get('msg')}")
    return (data.get("data") or {}).get("oppHits") or []


def fetch_detail(ctx: SourceContext, opp_id: str) -> dict:
    resp = ctx.fetcher.post(DETAIL_URL, json={"opportunityId": int(opp_id)}, headers={"Content-Type": "application/json"}, check_robots=False)
    data = resp.json()
    if data.get("errorcode") not in (0, None):
        raise ValueError(f"Grants.gov fetchOpportunity error: {data.get('msg')}")
    return data.get("data") or {}


def hit_hash(hit: dict) -> str:
    keys = ("id", "number", "title", "agencyCode", "openDate", "closeDate", "oppStatus", "docType")
    return sha256(json.dumps({k: hit.get(k) for k in keys}, sort_keys=True))


def build_raw(source_name: str, hit: dict, detail: dict, today: date, stale_days: int = 365, require_relevance: bool = True) -> RawItem:
    opp_id = str(hit["id"])
    rid = f"gg-{opp_id}"
    block = detail.get("synopsis") or detail.get("forecast") or {}
    is_forecast = not detail.get("synopsis") and bool(detail.get("forecast"))
    title = html_to_text(hit.get("title") or detail.get("opportunityTitle") or "")
    agency = block.get("agencyName") or hit.get("agency") or ""
    raw = RawItem(
        id=rid,
        source=source_name,
        source_kind="api",
        source_url=PUBLIC_URL.format(id=opp_id),
        title=title,
        official_url=PUBLIC_URL.format(id=opp_id),
        content_hash=hit_hash(hit),
    )

    applicant_types = [str(a.get("id")) for a in block.get("applicantTypes") or []]
    elig_desc = html_to_text(block.get("applicantEligibilityDesc") or "")
    keep, ng_ok, reason = foreign_eligibility(applicant_types, elig_desc)

    country = embassy_country(hit.get("agencyCode") or "")
    if country and country != "NG":
        raw.drop_reason = f"US embassy programme for {country} only"
        return raw
    named = title_country(title)
    if named and named not in ("NG", "US") and (hit.get("agencyCode") or "").startswith("DOS-"):
        raw.drop_reason = f"State Department programme for {named} only"
        return raw
    if named == "NG":
        country = "NG"
    if not keep:
        raw.drop_reason = reason
        return raw

    close = parse_mmddyyyy(hit.get("closeDate") or "") or parse_datestr(block.get("responseDateStr"))
    posted = parse_datestr(block.get("postingDateStr")) or parse_mmddyyyy(hit.get("openDate") or "")
    if close and close.year > today.year + 5:
        close = None  # placeholder dates such as 01/01/2099
    if not close and posted and (today - posted).days > stale_days:
        raw.drop_reason = f"no close date and posted more than {stale_days} days ago"
        return raw

    description = html_to_text(block.get("synopsisDesc") or block.get("forecastDesc") or "")
    if ng_ok is None and require_relevance and country != "NG" and not internationally_relevant(title, description):
        raw.drop_reason = "unrestricted but no international focus"
        return raw
    amount_max = _money(block.get("awardCeiling"))
    amount_min = _money(block.get("awardFloor"))
    if amount_min and amount_max and amount_min > amount_max:
        amount_min = None
    amount_text = None
    if amount_max and amount_min:
        amount_text = f"${amount_min:,.0f} – ${amount_max:,.0f}"
    elif amount_max:
        amount_text = f"Up to ${amount_max:,.0f}"

    est_due = parse_datestr(block.get("estApplicationResponseDateStr")) if is_forecast else None
    if is_forecast:
        how = "Forecasted: not open yet."
        if est_due:
            how += f" Estimated due date {est_due.isoformat()}."
        how += f" Apply on Grants.gov ({hit.get('number')}) once it is posted."
    else:
        how = f"Apply on Grants.gov using opportunity number {hit.get('number')}."

    hard = {
        "title": title,
        "funder": agency or None,
        "deadline": close.isoformat() if close and not is_forecast else None,
        "rolling": False,
        "currency": "USD" if (amount_max or amount_min) else None,
        "amount_min": amount_min,
        "amount_max": amount_max,
        "amount_text": amount_text,
        "how_to_apply": how,
        "official_url": raw.official_url,
    }
    if country == "NG":
        hard.update({"eligible_countries": ["NG"], "scope": "nigeria", "nigerians_eligible": True})
    elif ng_ok:
        hard["nigerians_eligible"] = True
    mapped = sorted({APPLICANT_MAP[c] for c in applicant_types if c in APPLICANT_MAP})
    if mapped:
        hard["applicant_types"] = mapped
    raw.hard = {k: v for k, v in hard.items() if v is not None or k in ("deadline",)}
    raw.soft = {"eligible_countries": ["ALL"], "scope": "global", "opportunity_type": "grant", "funding_model": "non_dilutive"}
    instruments = ", ".join(i.get("description", "") for i in block.get("fundingInstruments") or [] if isinstance(i, dict))
    categories = ", ".join(c.get("description", "") for c in block.get("fundingActivityCategories") or [] if isinstance(c, dict))
    raw.text = "\n".join(
        filter(
            None,
            [
                f"Agency: {agency}",
                f"Funding instrument: {instruments}" if instruments else "",
                f"Category: {categories}" if categories else "",
                f"Eligibility: {elig_desc}" if elig_desc else "",
                description,
                f"Contact: {block.get('agencyContactEmail') or block.get('agencyContactDesc') or ''}",
            ],
        )
    )
    raw.posted_at = posted.isoformat() if posted else None
    return raw


def collect(source: dict, ctx: SourceContext) -> list[RawItem]:
    opts = source.get("options") or {}
    rows = int(opts.get("rows_per_query", 50))
    max_items = int(opts.get("max_items", 80))
    max_details = int(opts.get("max_detail_requests", 40))
    stale_days = int(opts.get("stale_days", 365))
    require_relevance = bool(opts.get("require_international_focus", True))
    queries = opts.get("queries") or [{"keyword": "Nigeria"}]

    hits: dict[str, dict] = {}
    for q in queries:
        try:
            for hit in search(ctx, q, rows):
                hits.setdefault(str(hit["id"]), hit)
        except Exception as exc:  # one bad query must not stop the others
            log.warning("Grants.gov query %s failed: %s", q, exc)
    out: list[RawItem] = []
    details_used = 0
    for opp_id in sorted(hits, key=lambda x: int(x) if x.isdigit() else 0, reverse=True)[:max_items]:
        hit = hits[opp_id]
        h = hit_hash(hit)
        rid = f"gg-{opp_id}"
        if ctx.is_known(rid, h):
            out.append(RawItem(id=rid, source=source["name"], source_kind="api", source_url=PUBLIC_URL.format(id=opp_id), content_hash=h, unchanged=True))
            continue
        if details_used >= max_details:
            continue
        details_used += 1
        try:
            detail = fetch_detail(ctx, opp_id)
        except Exception as exc:
            log.warning("Grants.gov detail %s failed: %s", opp_id, exc)
            continue
        out.append(build_raw(source["name"], hit, detail, ctx.today, stale_days, require_relevance))
    return out
