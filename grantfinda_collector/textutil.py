"""HTML to main text, change-detection hashing, URL helpers."""

from __future__ import annotations

import html as _html
import re
from typing import Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .models import sha256

_DROP_TAGS = ("script", "style", "noscript", "svg", "nav", "header", "footer", "aside", "form", "iframe", "template", "button")
# Matched against single class/id tokens, e.g. "cookie-banner" or "sidebar", never "has-sidebar".
_NOISE_TOKEN = re.compile(
    r"^(?:cookie|consent|gdpr|newsletter|popup|modal|share|sharing|social|breadcrumbs?|menu|navbar|nav|sidebar|widget|related|comments?|advert|ads?)(?:[-_].*)?$",
    re.I,
)
_MAIN_SELECTORS = ("main", "article", "[role=main]", "#content", "#main", ".entry-content", ".post-content", ".content")


def soup_of(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "lxml")


def page_title(soup: BeautifulSoup) -> str:
    og = soup.find("meta", attrs={"property": "og:title"})
    if og and og.get("content"):
        return clean_space(og["content"])
    h1 = soup.find("h1")
    if h1 and h1.get_text(strip=True):
        return clean_space(h1.get_text(" ", strip=True))
    if soup.title and soup.title.string:
        return clean_space(soup.title.string)
    return ""


def extract_main_text(html: str) -> tuple[str, str]:
    """Return (title, main text) of an HTML page with navigation, scripts and banners removed."""
    soup = soup_of(html)
    title = page_title(soup)
    for tag in soup.find_all(_DROP_TAGS):
        tag.decompose()
    for tag in soup.find_all(True):
        if tag.attrs is None or tag.name in ("body", "main", "article", "html"):
            continue
        tokens = [tag.get("id") or ""] + list(tag.get("class") or [])
        if any(t and _NOISE_TOKEN.match(t) for t in tokens):
            # Large blocks are page content wrappers, whatever their class says.
            if len(tag.get_text(" ", strip=True)) < 1500:
                tag.decompose()
    root = None
    for sel in _MAIN_SELECTORS:
        found = soup.select_one(sel)
        if found and len(found.get_text(" ", strip=True)) > 200:
            root = found
            break
    if root is None:
        root = soup.body or soup
    text = root.get_text("\n", strip=True)
    return title, normalise_lines(text)


def html_to_text(html: str) -> str:
    if not html:
        return ""
    if "<" not in html:
        return clean_space(_html.unescape(html))
    return clean_space(soup_of(html).get_text(" ", strip=True))


def clean_space(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def normalise_lines(text: str) -> str:
    lines = [clean_space(l) for l in (text or "").splitlines()]
    return "\n".join(l for l in lines if l)


# Lines that change on every visit without the call itself changing.
_VOLATILE = re.compile(
    r"(\b\d+\s+(seconds?|minutes?|hours?|days?)\s+ago\b|©|copyright|all rights reserved|last updated|page views?|visitors?)",
    re.I,
)


def content_hash(text: str) -> str:
    """Hash of a page's main text, ignoring case, whitespace and volatile lines."""
    lines = [l.lower() for l in normalise_lines(text).splitlines() if not _VOLATILE.search(l)]
    return sha256("\n".join(lines))


def domain_of(url: Optional[str]) -> str:
    if not url:
        return ""
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def same_site(host: str, domain: str) -> bool:
    """True when host is domain or a subdomain of it."""
    host, domain = host.lower().lstrip("."), domain.lower().lstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if domain.startswith("www."):
        domain = domain[4:]
    return bool(host) and bool(domain) and (host == domain or host.endswith("." + domain))


def absolute_links(soup: BeautifulSoup, base_url: str) -> list[tuple[str, str]]:
    out = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        out.append((urljoin(base_url, href), clean_space(a.get_text(" ", strip=True))))
    return out


def truncate(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " …"
