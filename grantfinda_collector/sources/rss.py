"""Aggregator RSS feeds, used for discovery only.

We keep facts plus our own summary, and try to find the funder's official page in the
article. Premium/paywalled entries are skipped and never fetched."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Optional

import feedparser

from ..models import RawItem, sha256, short_id
from ..textutil import absolute_links, domain_of, extract_main_text, html_to_text, same_site, soup_of
from ..trust import is_open_host
from .base import SourceContext

log = logging.getLogger(__name__)

INCLUDE = re.compile(
    r"grant|fund(?:ing)?\b|prize|award|competition|challenge|accelerat|incubat|fellowship|investment|invest|pitch|"
    r"seed|bootcamp|venture|startup|start-up|innovation programme|call for proposals",
    re.I,
)
EXCLUDE = re.compile(
    r"\bjobs?\b|vacanc|internship|recruit|\bhiring\b|trainee|graduate programme|scholarships?\b(?!.*fellowship)|"
    r"\bconference\b|summit|symposium|webinar|online course|short course|\bmooc\b|masters|\bphd\b|undergraduate|"
    r"summer school|winter school|volunteer|consultan",
    re.I,
)
PAYWALL = re.compile(r"premium|members[- ]only|subscribe to (?:read|continue|unlock)|login to (?:read|view)|this content is restricted", re.I)
PAYWALL_PAGE = re.compile(r"members[- ]only|subscribe to (?:read|continue|unlock)|(?:login|log in|sign in) to (?:read|view|continue)|this content is (?:restricted|for premium)|become a premium member", re.I)
JOB_LINK = re.compile(r"careers?[./]|/careers?/|/jobs?/|jobs\.|/job/|recruit|workday|greenhouse\.io|lever\.co|smartrecruiters", re.I)
APPLY_TEXT = re.compile(r"apply|official|website|more (?:info|information|details)|visit|application|register|learn more|click here|call|programme page|program page", re.I)
SKIP_LINK = re.compile(r"/(?:tag|category|author|feed|page|wp-content|wp-login|share|comment)s?/|\.(?:jpg|png|gif|pdf)$|[?&](?:share|replytocom)=", re.I)


def entry_is_relevant(title: str, categories: list[str]) -> bool:
    blob = f"{title} {' '.join(categories)}"
    return bool(INCLUDE.search(blob)) and not EXCLUDE.search(title)


def find_official_link(html: str, page_url: str, aggregator_domain: str) -> Optional[str]:
    soup = soup_of(html)
    scope = soup.select_one("article .entry-content, .entry-content, article, .post-content, main") or soup
    best, fallback = None, None
    for url, text in absolute_links(scope, page_url):
        host = domain_of(url)
        if not host or same_site(host, aggregator_domain) or is_open_host(url) or SKIP_LINK.search(url):
            continue
        if re.search(r"amazon\.|doubleclick|googleadservices|googlesyndication|addtoany|sharethis|feedburner|gravatar|wp\.me", host):
            continue
        if APPLY_TEXT.search(text):
            best = url
            break
        fallback = fallback or url
    return best or fallback


def _published(entry) -> Optional[str]:
    t = entry.get("published_parsed") or entry.get("updated_parsed")
    if not t:
        return None
    return datetime(*t[:6], tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_feed(content: bytes) -> list[dict]:
    feed = feedparser.parse(content)
    out = []
    for e in feed.entries:
        link = e.get("link")
        if not link:
            continue
        out.append(
            {
                "title": html_to_text(e.get("title", "")),
                "link": link,
                "summary": html_to_text(e.get("summary", "")),
                "categories": [t.get("term", "") for t in e.get("tags", []) if t.get("term")],
                "published": _published(e),
            }
        )
    return out


def collect(source: dict, ctx: SourceContext) -> list[RawItem]:
    opts = source.get("options") or {}
    max_items = int(opts.get("max_items", 15))
    fetch_articles = bool(opts.get("fetch_articles", True))
    resp = ctx.fetcher.get(source["url"])
    entries = parse_feed(resp.content)
    agg_domain = domain_of(source.get("site") or source["url"])
    out: list[RawItem] = []
    for e in entries[:max_items * 2]:
        if len(out) >= max_items:
            break
        if not entry_is_relevant(e["title"], e["categories"]):
            continue
        if PAYWALL.search(" ".join([e["link"], e["summary"], " ".join(e["categories"])])):
            continue
        rid = short_id("rss", e["link"])
        h = sha256("|".join([e["title"], e["link"], e["summary"]]))
        if ctx.is_known(rid, h):
            out.append(RawItem(id=rid, source=source["name"], source_kind="aggregator", source_url=e["link"], content_hash=h, unchanged=True))
            continue
        text, official = e["summary"], None
        if fetch_articles and ctx.budget.take():
            try:
                page = ctx.fetcher.get(e["link"])
                _, article = extract_main_text(page.text)
                if PAYWALL_PAGE.search(article[:5000]):
                    continue  # paywalled: never use premium content
                text = article or text
                official = find_official_link(page.text, e["link"], agg_domain)
            except Exception as exc:
                log.info("article fetch failed for %s: %s", e["link"], exc)
        raw = RawItem(
            id=rid,
            source=source["name"],
            source_kind="aggregator",
            source_url=e["link"],
            title=e["title"],
            text=text,
            official_url=official,
            content_hash=h,
            posted_at=e["published"],
        )
        raw.hard = {"official_url": official} if official else {}
        if official and JOB_LINK.search(official):
            raw.drop_reason = "job posting (official link is a careers site)"
        out.append(raw)
    return out
