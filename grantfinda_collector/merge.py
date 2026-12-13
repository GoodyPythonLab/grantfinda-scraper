"""Eligibility filter, de-duplication, pruning, ordering, cap."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta
from typing import Optional

VERIFICATION_RANK = {"verified": 0, "listed": 1, "unconfirmed": 2}


def normalise(text: Optional[str]) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    return re.sub(r"^the ", "", text)


def dedupe_key(item: dict) -> str:
    return f"{normalise(item.get('title'))}|{normalise(item.get('funder'))}"


def _url_key(url: Optional[str]) -> str:
    url = (url or "").split("#")[0].split("?")[0].rstrip("/").lower()
    return re.sub(r"^https?://(www\.)?", "", url)


def _pick(items: list[dict], key_fn) -> list[dict]:
    best: dict[str, dict] = {}
    passthrough = []
    for item in items:
        key = key_fn(item)
        if not key:
            passthrough.append(item)
            continue
        cur = best.get(key)
        if cur is None or _better(item, cur):
            best[key] = item
    return list(best.values()) + passthrough


def dedupe(items: list[dict]) -> list[dict]:
    """Keep one item per normalised title + funder: best verified, then most recently updated.

    Aggregator items (verification "listed") that point to the same official page are also one item."""
    out = _pick(items, dedupe_key)
    return _pick(out, lambda i: _url_key(i.get("official_url")) if i.get("verification") == "listed" else "")


def _completeness(item: dict) -> int:
    return sum(1 for k in ("funder", "deadline", "amount_text", "official_url") if item.get(k))


def _better(a: dict, b: dict) -> bool:
    """Best verification, then most complete, then most recently updated, then id (stable)."""
    ra = (VERIFICATION_RANK.get(a.get("verification"), 3), -_completeness(a), -_ts(a.get("updated_at")), a["id"])
    rb = (VERIFICATION_RANK.get(b.get("verification"), 3), -_completeness(b), -_ts(b.get("updated_at")), b["id"])
    return ra < rb


def _ts(value: Optional[str]) -> int:
    """Sortable integer from an ISO timestamp (YYYY-MM-DDTHH:MM:SSZ)."""
    digits = re.sub(r"\D", "", value or "")[:14]
    return int(digits.ljust(14, "0")) if digits else 0


def prune(items: list[dict], today: date, last_seen: dict[str, str], stale_days: int = 90) -> list[dict]:
    """Remove items whose deadline has passed, and items without a deadline not seen for stale_days."""
    cutoff = (today - timedelta(days=stale_days)).isoformat()
    out = []
    for item in items:
        deadline = item.get("deadline")
        if deadline:
            if deadline < today.isoformat():
                continue
        else:
            seen = last_seen.get(item["id"]) or (item.get("updated_at") or "")[:10]
            if seen and seen < cutoff:
                continue
        out.append(item)
    return out


def sort_items(items: list[dict], today: date, soon_days: int = 60) -> list[dict]:
    """Deadlines in the next soon_days first (soonest first), then everything else newest first."""
    horizon = (today + timedelta(days=soon_days)).isoformat()
    t = today.isoformat()
    soon = [i for i in items if i.get("deadline") and t <= i["deadline"] <= horizon]
    soon_ids = {i["id"] for i in soon}
    rest = [i for i in items if i["id"] not in soon_ids]
    soon.sort(key=lambda i: (i["deadline"], -_ts(i.get("posted_at")), i["id"]))
    rest.sort(key=lambda i: (-_ts(i.get("posted_at")), i["id"]))
    return soon + rest


def finalise(items: list[dict], today: date, last_seen: dict[str, str], cfg: dict) -> list[dict]:
    kept = [i for i in items if i.get("nigerians_eligible") is not False]
    kept = dedupe(kept)
    kept = prune(kept, today, last_seen, int(cfg.get("stale_no_deadline_days", 90)))
    kept = sort_items(kept, today, int(cfg.get("priority_deadline_days", 60)))
    return kept[: int(cfg.get("max_items_total", 2000))]


def closing_soon(items: list[dict], today: date, days: int = 14) -> list[dict]:
    end = (today + timedelta(days=days)).isoformat()
    t = today.isoformat()
    soon = [i for i in items if i.get("deadline") and t <= i["deadline"] <= end]
    return sorted(soon, key=lambda i: (i["deadline"], i["id"]))
