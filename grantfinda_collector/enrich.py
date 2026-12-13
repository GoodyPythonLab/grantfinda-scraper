"""Turn a RawItem into a finished opportunity.

Value priority per field: hard facts from the source > Gemini > curated defaults (soft) > rules."""

from __future__ import annotations

import re
from typing import Iterable, Optional

from . import rules
from .models import (
    APPLICANT_TYPES,
    FUNDING_MODELS,
    OPPORTUNITY_TYPES,
    SCOPES,
    SECTORS,
    RawItem,
    empty_item,
    ordered,
)
from .textutil import clean_space, truncate
from .trust import detect_red_flags, verification_level

# Hard values that win even when they are None (an API with no deadline means "no deadline").
HARD_NULLABLE = {"deadline", "rolling"}


def rule_fields(raw: RawItem) -> dict:
    blob = f"{raw.title}\n{raw.text}"
    deadline, rolling = rules.parse_deadline(blob)
    out = {
        "title": raw.title,
        "funder": rules.guess_funder(raw.title, raw.text),
        "opportunity_type": rules.guess_type(raw.title, raw.text),
        "sectors": rules.guess_sectors(raw.title, raw.text),
        "applicant_types": rules.guess_applicant_types(raw.title, raw.text),
        "deadline": deadline,
        "rolling": rolling,
        "application_fee": rules.detect_application_fee(blob),
    }
    out.update({k: v for k, v in rules.guess_eligibility(blob).items() if v not in (None, [])})
    out.update({k: v for k, v in rules.parse_amounts(blob).items() if v is not None})
    return out


def is_opportunity(raw: RawItem, ai: Optional[dict]) -> tuple[bool, str]:
    if raw.source_kind in ("api", "submission"):
        return True, ""
    if ai is not None:
        return (True, "") if ai.get("is_open_opportunity") else (False, "AI: no open funding call on this page")
    if raw.source_kind == "watchlist" and not rules.looks_like_open_call(raw.text):
        return False, "rules: no open call detected on page"
    return True, ""


def _funding_model(otype: str, text: str) -> str:
    # "equity" alone is often "gender equity": require investment wording.
    equity = re.search(
        r"equity (?:investment|stake|financing|funding|capital|in (?:your|the) (?:company|startup))|in exchange for (?:a )?(?:\d+(?:\.\d+)?\s?% )?(?:stake|equity|shares)|"
        r"\btakes? (?:an? )?(?:\d+(?:\.\d+)?\s?% )?(?:equity|stake)|\bSAFE note|convertible note",
        text,
        re.I,
    )
    grant = re.search(r"non-dilutive|\bgrants?\b|no equity|equity-free|cash prize", text, re.I)
    if otype == "equity_investment":
        return "mixed" if grant and re.search(r"non-dilutive|equity-free", text, re.I) else "equity"
    if equity and grant:
        return "mixed"
    if equity and otype == "accelerator":
        return "equity"
    if otype in ("grant", "prize", "fellowship", "government_programme", "pitch_competition"):
        return "non_dilutive"
    if re.search(r"in-kind|cloud credits|technical support only|mentorship only", text, re.I):
        return "in_kind"
    if grant:
        return "non_dilutive"
    return "unknown"


def _num(v):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f.is_integer() else round(f, 2)


def _iso_ts(value: Optional[str], fallback: str) -> str:
    if not value:
        return fallback
    value = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return value + "T00:00:00Z"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value):
        return value
    d = rules.parse_iso_date(value)
    return d + "T00:00:00Z" if d else fallback


def build_item(
    raw: RawItem,
    ai: Optional[dict],
    now: str,
    official_domains: Iterable[str] = (),
    previous: Optional[dict] = None,
) -> dict:
    official_domains = list(official_domains)
    ai = ai or {}
    rule = rule_fields(raw)
    layers = (raw.hard, ai, raw.soft, rule)

    def pick(field: str):
        for i, layer in enumerate(layers):
            if field not in layer:
                continue
            v = layer[field]
            if i == 0 and field in HARD_NULLABLE:
                return v
            if v not in (None, [], ""):
                return v
        return None

    item = empty_item()
    item["id"] = raw.id
    item["title"] = truncate(clean_space(pick("title") or raw.title or "Untitled opportunity"), 160)
    item["funder"] = pick("funder")
    otype = pick("opportunity_type")
    item["opportunity_type"] = otype if otype in OPPORTUNITY_TYPES else "grant"
    item["sectors"] = [s for s in (pick("sectors") or []) if s in SECTORS][:4]
    item["applicant_types"] = [a for a in (pick("applicant_types") or []) if a in APPLICANT_TYPES]

    countries = [str(c).upper() for c in (pick("eligible_countries") or [])]
    item["eligible_countries"] = ["ALL"] if "ALL" in countries else sorted(dict.fromkeys(countries))
    scope = pick("scope")
    item["scope"] = scope if scope in SCOPES else (rules.scope_from_countries(item["eligible_countries"]) or "global")
    ng = pick("nigerians_eligible")
    if ng is None and item["eligible_countries"]:
        ng = "NG" in item["eligible_countries"] or "ALL" in item["eligible_countries"]
    item["nigerians_eligible"] = ng

    # Amounts come as one unit: never mix a min from one layer with a currency from another.
    for layer in layers:
        if any(layer.get(k) is not None for k in ("amount_min", "amount_max", "amount_text")):
            item["amount_min"] = _num(layer.get("amount_min"))
            item["amount_max"] = _num(layer.get("amount_max"))
            item["currency"] = layer.get("currency")
            item["amount_text"] = layer.get("amount_text")
            if not item["amount_text"] and item["currency"] and (item["amount_max"] or item["amount_min"]):
                value = item["amount_max"] or item["amount_min"]
                item["amount_text"] = ("Up to " if item["amount_max"] and not item["amount_min"] else "") + rules.format_amount(value, item["currency"])
            break

    deadline = rules.parse_iso_date(pick("deadline")) if pick("deadline") else None
    item["deadline"] = deadline
    item["rolling"] = False if deadline else bool(pick("rolling"))
    item["application_fee"] = pick("application_fee")

    fm = pick("funding_model")
    item["funding_model"] = fm if fm in FUNDING_MODELS and fm != "unknown" else _funding_model(item["opportunity_type"], f"{raw.title}\n{raw.text}")

    official = pick("official_url")
    item["official_url"] = official if official and re.match(r"^https?://", official) else None
    item["source"] = raw.source
    item["source_url"] = raw.source_url or item["official_url"]
    item["verification"] = verification_level(raw.source_kind, item["official_url"], official_domains)

    item["summary"] = pick("summary") or rules.template_summary(item)
    item["eligibility_points"] = (pick("eligibility_points") or rules.template_eligibility(item))[:4]
    item["how_to_apply"] = pick("how_to_apply") or (
        "Apply on the official website linked here."
        if item["official_url"]
        else "No official page found yet: confirm with the funder before applying."
    )
    item["red_flags"] = detect_red_flags(item, raw.text, official_domains)
    item["posted_at"] = (previous or {}).get("posted_at") or _iso_ts(raw.posted_at, now)
    item["updated_at"] = now
    item["country"] = "NG"
    return ordered(item)
