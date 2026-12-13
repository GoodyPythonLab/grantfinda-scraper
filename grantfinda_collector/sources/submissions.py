"""Organiser submissions: a hand-edited JSON file (data/submissions.json) merged like any other source."""

from __future__ import annotations

import json
import logging
import os

from ..models import FIELDS, LIST_FIELDS, RawItem, sha256, short_id
from .base import SourceContext

log = logging.getLogger(__name__)

# Fields an organiser may set. id, verification, red_flags, source and timestamps are always computed.
ALLOWED = set(FIELDS) - {"id", "verification", "red_flags", "source", "source_url", "updated_at", "country"}


def load(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    items = data.get("items", []) if isinstance(data, dict) else data
    return [i for i in items if isinstance(i, dict) and i.get("title")]


def collect(source: dict, ctx: SourceContext) -> list[RawItem]:
    path = source["url"]
    if ctx.base_dir and not os.path.isabs(path):
        path = os.path.join(ctx.base_dir, path)
    out = []
    for entry in load(path):
        hard = {k: v for k, v in entry.items() if k in ALLOWED and v not in (None, "")}
        for k in LIST_FIELDS:
            if k in hard and not isinstance(hard[k], list):
                hard.pop(k)
        key = f"{entry['title'].strip().lower()}|{(entry.get('funder') or '').strip().lower()}"
        raw = RawItem(
            id=short_id("sub", key),
            source=source["name"],
            source_kind="submission",
            source_url=entry.get("official_url") or entry.get("source_url") or "",
            title=entry["title"],
            text="\n".join(str(entry.get(k) or "") for k in ("summary", "how_to_apply", "details", "contact")),
            official_url=entry.get("official_url"),
            hard=hard,
            content_hash=sha256(json.dumps(entry, sort_keys=True, ensure_ascii=False)),
            posted_at=entry.get("posted_at"),
        )
        out.append(raw)
    return out
