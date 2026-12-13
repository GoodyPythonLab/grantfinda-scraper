"""Funder watchlist: fetch an official page, extract its main text, hash it.

The pipeline only processes a page again when its hash changed (see pipeline.is_known)."""

from __future__ import annotations

import logging

from ..http import FetchError
from ..models import RawItem, short_id
from ..textutil import content_hash, extract_main_text
from .base import SourceContext

log = logging.getLogger(__name__)

SOFT_KEYS = ("opportunity_type", "scope", "eligible_countries", "applicant_types", "sectors", "funding_model")


def page_id(url: str) -> str:
    return short_id("wl", url)


def build_raw(source: dict, html: str) -> RawItem:
    title, text = extract_main_text(html)
    url = source["url"]
    raw = RawItem(
        id=page_id(url),
        source=source["name"],
        source_kind="watchlist",
        source_url=url,
        title=title or source.get("funder") or source["name"],
        text=text,
        official_url=url,
        content_hash=content_hash(text),
    )
    raw.hard = {"funder": source.get("funder") or source["name"], "official_url": url}
    raw.soft = {k: source[k] for k in SOFT_KEYS if source.get(k) not in (None, [], "")}
    raw.soft.setdefault("title", source["name"])
    return raw


def collect(source: dict, ctx: SourceContext) -> list[RawItem]:
    if not ctx.budget.take():
        raise FetchError("page cap for this run reached; page not checked")
    resp = ctx.fetcher.get(source["url"])
    ctype = resp.headers.get("Content-Type", "")
    if "html" not in ctype and "xml" not in ctype and ctype:
        raise FetchError(f"unexpected content type {ctype}")
    raw = build_raw(source, resp.text)
    if len(raw.text) < 150:
        raise FetchError("page has almost no text (probably rendered by JavaScript)")
    return [raw]
