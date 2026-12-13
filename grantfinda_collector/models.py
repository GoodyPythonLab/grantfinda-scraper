"""Opportunity schema: allowed values, field order, the raw item passed between stages."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional

OPPORTUNITY_TYPES = (
    "grant",
    "pitch_competition",
    "accelerator",
    "equity_investment",
    "fellowship",
    "government_programme",
    "prize",
)
APPLICANT_TYPES = ("individual", "startup", "sme", "ngo", "researcher", "student", "creative", "government")
SCOPES = ("nigeria", "africa", "global")
FUNDING_MODELS = ("non_dilutive", "equity", "mixed", "in_kind", "unknown")
VERIFICATION_LEVELS = ("verified", "listed", "unconfirmed")
SECTORS = (
    "agriculture",
    "technology",
    "fintech",
    "health",
    "education",
    "climate",
    "energy",
    "environment",
    "creative_arts",
    "media",
    "manufacturing",
    "research",
    "social_impact",
    "women",
    "youth",
    "governance",
    "water_sanitation",
    "trade",
    "general",
)
CURRENCIES = ("NGN", "USD", "EUR", "GBP", "CAD", "ZAR", "KES", "GHS", "CHF")

# Output order of every item in docs/*.json.
FIELDS = (
    "id",
    "title",
    "funder",
    "opportunity_type",
    "sectors",
    "applicant_types",
    "scope",
    "eligible_countries",
    "nigerians_eligible",
    "amount_min",
    "amount_max",
    "currency",
    "amount_text",
    "funding_model",
    "deadline",
    "rolling",
    "application_fee",
    "summary",
    "eligibility_points",
    "how_to_apply",
    "official_url",
    "source",
    "source_url",
    "verification",
    "red_flags",
    "posted_at",
    "updated_at",
    "country",
)

LIST_FIELDS = ("sectors", "applicant_types", "eligible_countries", "eligibility_points", "red_flags")

# ISO 3166-1 alpha-2 codes of African countries (including Western Sahara).
AFRICA_ISO2 = (
    "AO BF BI BJ BW CD CF CG CI CM CV DJ DZ EG EH ER ET GA GH GM GN GQ GW KE KM LR LS LY MA MG ML MR "
    "MU MW MZ NA NE NG RW SC SD SL SN SO SS ST SZ TD TG TN TZ UG ZA ZM ZW"
).split()
NORTH_AFRICA_ISO2 = ("DZ", "EG", "LY", "MA", "TN", "EH")
SUB_SAHARAN_ISO2 = tuple(c for c in AFRICA_ISO2 if c not in NORTH_AFRICA_ISO2)
WEST_AFRICA_ISO2 = ("BJ", "BF", "CV", "CI", "GM", "GH", "GN", "GW", "LR", "ML", "MR", "NE", "NG", "SN", "SL", "TG")


@dataclass
class RawItem:
    """What a source hands to the pipeline before enrichment.

    hard: facts from a structured source; they always win.
    soft: curated defaults (e.g. from config); used when neither AI nor rules found a value.
    """

    id: str
    source: str
    source_kind: str  # api | watchlist | aggregator | submission
    source_url: str
    title: str = ""
    text: str = ""
    official_url: Optional[str] = None
    hard: dict = field(default_factory=dict)
    soft: dict = field(default_factory=dict)
    content_hash: str = ""
    unchanged: bool = False  # the source knows this item and its content hash have not changed
    drop_reason: Optional[str] = None  # set when the source rejects the item (e.g. not eligible)
    posted_at: Optional[str] = None

    def compute_hash(self) -> str:
        if not self.content_hash:
            payload = json.dumps(
                {"t": self.title, "x": self.text, "h": self.hard, "u": self.official_url},
                sort_keys=True,
                ensure_ascii=False,
                default=str,
            )
            self.content_hash = sha256(payload)
        return self.content_hash


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def short_id(prefix: str, key: str, length: int = 12) -> str:
    return f"{prefix}-{hashlib.sha1(key.encode('utf-8')).hexdigest()[:length]}"


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def empty_item() -> dict[str, Any]:
    item: dict[str, Any] = {f: None for f in FIELDS}
    for f in LIST_FIELDS:
        item[f] = []
    item["rolling"] = False
    item["funding_model"] = "unknown"
    item["verification"] = "unconfirmed"
    item["country"] = "NG"
    return item


def ordered(item: dict) -> dict:
    """Return the item with keys in FIELDS order and nothing else."""
    return {f: item.get(f) for f in FIELDS}
