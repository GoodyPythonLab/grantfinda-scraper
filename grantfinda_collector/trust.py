"""Verification levels and scam red flags."""

from __future__ import annotations

import re
from typing import Iterable, Optional

from .rules import FREE_EMAIL_DOMAINS, USD_RATE, detect_application_fee, find_emails
from .textutil import domain_of, same_site

# Domains that belong to governments and intergovernmental bodies.
OFFICIAL_SUFFIXES = (
    ".gov.ng", ".gov", ".gov.uk", ".gc.ca", ".europa.eu", ".int", ".un.org", ".undp.org", ".unicef.org",
    ".worldbank.org", ".afdb.org", ".edu.ng",
)
OFFICIAL_DOMAINS = {"grants.gov", "europa.eu", "un.org", "undp.org", "unicef.org", "worldbank.org", "afdb.org", "cbn.gov.ng"}

# Hosts anyone can publish on: never proof of an official page.
OPEN_HOSTS = (
    "blogspot.com", "wordpress.com", "wixsite.com", "weebly.com", "sites.google.com", "docs.google.com",
    "forms.gle", "bit.ly", "tinyurl.com", "linktr.ee", "medium.com", "facebook.com", "fb.com", "instagram.com",
    "twitter.com", "x.com", "t.me", "telegram.me", "wa.me", "whatsapp.com", "chat.whatsapp.com", "tiktok.com",
    "linkedin.com", "youtube.com", "netlify.app", "vercel.app", "github.io", "000webhostapp.com",
)


def is_open_host(url_or_host: str) -> bool:
    host = domain_of(url_or_host) if "/" in url_or_host else url_or_host.lower()
    return any(same_site(host, h) for h in OPEN_HOSTS)


def is_official_domain(url: Optional[str], official_domains: Iterable[str] = ()) -> bool:
    host = domain_of(url)
    if not host or is_open_host(host):
        return False
    if host in OFFICIAL_DOMAINS or any(host.endswith(s) for s in OFFICIAL_SUFFIXES) or any(same_site(host, d) for d in OFFICIAL_DOMAINS):
        return True
    return any(same_site(host, d) for d in official_domains if d)


def verification_level(source_kind: str, official_url: Optional[str], official_domains: Iterable[str] = ()) -> str:
    """verified: official_url is on the funder's/government's own domain.
    listed: found via an aggregator (or a submission) and an official page was found.
    unconfirmed: no official page."""
    if not official_url or is_open_host(official_url):
        return "unconfirmed"
    if source_kind == "aggregator":
        return "listed"
    if source_kind in ("api", "watchlist"):
        return "verified"
    return "verified" if is_official_domain(official_url, official_domains) else "listed"


# --------------------------------------------------------------------------- red flags

FLAG_FEE = "Asks for a fee to apply or to release/process funds"
FLAG_BANK = "Asks for bank details, BVN, card or PIN"
FLAG_CHAT_ONLY = "Contact only through WhatsApp or Telegram"
FLAG_GUARANTEED = "Promises guaranteed approval or payment"
FLAG_IMPERSONATION = "Uses government, CBN, presidential or celebrity names on a non-official website"
FLAG_FREE_EMAIL = "Only contact is a free email address (e.g. Gmail, Yahoo)"
FLAG_UNREALISTIC = "Very large amount with no clear funder"

_RELEASE_FEE = re.compile(
    r"(?:release|processing|clearance|activation|disbursement|approval|transfer|unlock|handling)\s+(?:fees?|charges?)|"
    r"pay[^.]{0,40}(?:to (?:receive|release|process|claim|unlock|activate)|before (?:payment|disbursement|you receive))",
    re.I,
)
_BANK = re.compile(
    r"\bBVN\b|\bPIN\b|\bCVV\b|\bATM\b|(?i:bank verification number|card (?:number|details|pin)|"
    r"(?:send|provide|submit|share|enter|fill in|drop)[^.]{0,25}(?:bank (?:details|account)|account (?:number|details)))"
)
_CHAT = re.compile(r"whatsapp|wa\.me|telegram|t\.me/", re.I)
_GUARANTEED = re.compile(r"guarantee[ds]?\b[^.]{0,30}(?:approv|fund|grant|payment|selection|loan|disburse)|(?:approv\w*|funding|grant|payment|selection|loan)\s+(?:is|are|will be)\s+(?:100\s?% )?guaranteed|100\s?% (?:approval|guaranteed)|instant approval|no rejection", re.I)
_PUBLIC_NAMES = re.compile(
    r"\bFG\b|federal government|\bCBN\b|central bank of nigeria|presidential (?:grant|fund|scheme|empowerment|initiative|palliative|intervention|loan)|"
    r"\bpresident (?:tinubu|buhari|bola)|\btinubu\b|\bbuhari\b|first lady|\bdangote\b|\botedola\b|\belumelu\b|\badenuga\b|"
    r"\bdavido\b|\bwizkid\b|\bburna boy\b|\bnnpc\b|federal ministry|\bshettima\b|\bobi cubana\b",
    re.I,
)


def _usd(amount: Optional[float], currency: Optional[str]) -> float:
    if not amount or not currency:
        return 0.0
    return float(amount) * USD_RATE.get(currency, 1.0)


def detect_red_flags(item: dict, text: str = "", official_domains: Iterable[str] = ()) -> list[str]:
    blob = "\n".join(filter(None, [item.get("title"), item.get("summary"), item.get("how_to_apply"), text]))
    flags: list[str] = []
    home_url = item.get("official_url") or item.get("source_url")
    official_home = is_official_domain(home_url, official_domains)

    if item.get("application_fee") is True or detect_application_fee(blob) is True or _RELEASE_FEE.search(blob):
        flags.append(FLAG_FEE)

    if _BANK.search(blob) and not (official_home and re.search(r"\bBVN\b", blob) and not re.search(r"\bPIN\b|card", blob)):
        flags.append(FLAG_BANK)

    emails = find_emails(blob)
    non_chat_contact = bool(item.get("official_url")) and not is_open_host(item["official_url"])
    non_chat_contact = non_chat_contact or any(e.split("@")[1] not in FREE_EMAIL_DOMAINS for e in emails)
    if _CHAT.search(blob) and not non_chat_contact:
        flags.append(FLAG_CHAT_ONLY)

    if _GUARANTEED.search(blob):
        flags.append(FLAG_GUARANTEED)

    if _PUBLIC_NAMES.search(blob) and not official_home:
        flags.append(FLAG_IMPERSONATION)

    if emails and all(e.split("@")[1] in FREE_EMAIL_DOMAINS for e in emails) and not official_home:
        flags.append(FLAG_FREE_EMAIL)

    big = max(_usd(item.get("amount_max"), item.get("currency")), _usd(item.get("amount_min"), item.get("currency")))
    if big >= 250_000 and (not item.get("funder") or item.get("verification") == "unconfirmed"):
        flags.append(FLAG_UNREALISTIC)
    return flags
