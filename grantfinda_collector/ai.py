"""Gemini extraction with strict JSON validation, throttling and a per-run call cap."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, Callable, Optional

import requests

from .models import APPLICANT_TYPES, CURRENCIES, FUNDING_MODELS, OPPORTUNITY_TYPES, SCOPES, SECTORS, RawItem
from .rules import parse_iso_date
from .textutil import truncate

log = logging.getLogger(__name__)

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_MODEL = "gemini-flash-latest"
PLACEHOLDER_KEY = "YOUR_GEMINI_API_KEY"

AI_FIELDS = (
    "is_open_opportunity",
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
)

SYSTEM_RULES = f"""You extract facts about ONE funding opportunity for Nigerian applicants from the text given.
Reply with ONE JSON object only, no markdown, with exactly these keys:
is_open_opportunity (bool: true only if the text describes a specific grant, prize, pitch competition, accelerator, equity investment call, funded fellowship or government funding programme that is open now, forthcoming or rolling; false for jobs, scholarships for tuition only, conferences, courses, news, or a page with no current call),
title (string, the programme name, max 120 chars),
funder (string or null),
opportunity_type (one of {list(OPPORTUNITY_TYPES)}),
sectors (list, from {list(SECTORS)}, max 4),
applicant_types (list, from {list(APPLICANT_TYPES)}),
scope (one of {list(SCOPES)} or null),
eligible_countries (list of ISO 3166-1 alpha-2 codes, or ["ALL"]; [] if not stated),
nigerians_eligible (true, false or null),
amount_min (number or null), amount_max (number or null),
currency (ISO 4217 code such as NGN, USD, EUR, GBP, or null),
amount_text (short string such as "Up to $50,000", or null),
funding_model (one of {list(FUNDING_MODELS)}),
deadline ("YYYY-MM-DD" or null),
rolling (bool),
application_fee (true, false or null),
summary (string: your own words, at most 2 sentences),
eligibility_points (list of at most 4 short strings, your own words),
how_to_apply (one short sentence),
official_url (the funder's own application or information URL found in the text, or null).
Rules:
- Write the summary and eligibility points in your own words. Never copy long passages.
- If a field is not stated in the text, return null (or [] for lists). Never guess amounts or deadlines.
- Amounts are plain numbers without commas or symbols. Keep the original currency; do not convert.
- A deadline that is only a month or has no year is null.
"""


class AIUnavailable(Exception):
    pass


def validate(data: Any) -> tuple[Optional[dict], list[str]]:
    """Check a model reply against the schema. Returns (cleaned, errors)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return None, ["reply is not a JSON object"]
    missing = [k for k in AI_FIELDS if k not in data]
    if missing:
        errors.append(f"missing keys: {missing}")
    out: dict[str, Any] = {}

    def enum(key, allowed, nullable=True):
        v = data.get(key)
        if v is None and nullable:
            return None
        if v not in allowed:
            errors.append(f"{key}={v!r} not in {list(allowed)}")
            return None
        return v

    def listof(key, allowed=None, maxlen=None):
        v = data.get(key)
        if v is None:
            return []
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            errors.append(f"{key} must be a list of strings")
            return []
        if allowed is not None:
            bad = [x for x in v if x not in allowed]
            if bad:
                errors.append(f"{key} has invalid values {bad}")
            v = [x for x in v if x in allowed]
        v = list(dict.fromkeys(x.strip() for x in v if x.strip()))
        return v[:maxlen] if maxlen else v

    def boolean(key, nullable=True):
        v = data.get(key)
        if v is None and nullable:
            return None
        if not isinstance(v, bool):
            errors.append(f"{key} must be boolean")
            return None
        return v

    def text(key, maxlen=600):
        v = data.get(key)
        if v is None:
            return None
        if not isinstance(v, str):
            errors.append(f"{key} must be a string")
            return None
        v = v.strip()
        return truncate(v, maxlen) if v else None

    def number(key):
        v = data.get(key)
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
            errors.append(f"{key} must be a non-negative number")
            return None
        return float(v)

    out["is_open_opportunity"] = boolean("is_open_opportunity", nullable=False)
    out["title"] = text("title", 160)
    out["funder"] = text("funder", 160)
    out["opportunity_type"] = enum("opportunity_type", OPPORTUNITY_TYPES)
    out["sectors"] = listof("sectors", SECTORS, 4)
    out["applicant_types"] = listof("applicant_types", APPLICANT_TYPES)
    out["scope"] = enum("scope", SCOPES)
    countries = listof("eligible_countries")
    bad = [c for c in countries if c != "ALL" and not re.fullmatch(r"[A-Z]{2}", c)]
    if bad:
        errors.append(f"eligible_countries has invalid codes {bad}")
    out["eligible_countries"] = [c for c in countries if c not in bad]
    out["nigerians_eligible"] = boolean("nigerians_eligible")
    out["amount_min"] = number("amount_min")
    out["amount_max"] = number("amount_max")
    cur = data.get("currency")
    if cur is not None and cur not in CURRENCIES:
        if isinstance(cur, str) and re.fullmatch(r"[A-Z]{3}", cur):
            out["currency"] = cur
        else:
            errors.append(f"currency={cur!r} is not an ISO 4217 code")
            out["currency"] = None
    else:
        out["currency"] = cur
    out["amount_text"] = text("amount_text", 80)
    out["funding_model"] = enum("funding_model", FUNDING_MODELS) or "unknown"
    dl = data.get("deadline")
    out["deadline"] = parse_iso_date(dl) if dl else None
    if dl and not out["deadline"]:
        errors.append(f"deadline={dl!r} is not YYYY-MM-DD")
    out["rolling"] = bool(boolean("rolling"))
    out["application_fee"] = boolean("application_fee")
    out["summary"] = two_sentences(text("summary", 400))
    out["eligibility_points"] = [truncate(p, 120) for p in listof("eligibility_points", maxlen=4)]
    out["how_to_apply"] = text("how_to_apply", 300)
    url = text("official_url", 500)
    out["official_url"] = url if url and re.match(r"^https?://", url) else None
    if out["amount_min"] and out["amount_max"] and out["amount_min"] > out["amount_max"]:
        errors.append("amount_min is larger than amount_max")
    if (out["amount_min"] or out["amount_max"]) and not out["currency"]:
        errors.append("amount given without currency")
    return (out if not errors else None), errors


_SENTENCE_END = re.compile(r"(?<=[a-z0-9)\]][.!?])\s+(?=[A-Z0-9])")


def two_sentences(text: Optional[str]) -> Optional[str]:
    """Keep at most the first two sentences (abbreviations like U.S. do not end a sentence)."""
    if not text:
        return text
    parts = _SENTENCE_END.split(text)
    return " ".join(parts[:2]).strip()


def build_prompt(raw: RawItem, max_chars: int = 12000, known: Optional[dict] = None) -> str:
    facts = {k: v for k, v in (known or {}).items() if v not in (None, [], "")}
    parts = [SYSTEM_RULES, f"Source: {raw.source} ({raw.source_url})"]
    if facts:
        parts.append("Facts already known from a structured source (keep them): " + json.dumps(facts, ensure_ascii=False, default=str))
    parts.append(f"Title as published: {raw.title}")
    parts.append("Text:\n<<<\n" + truncate(raw.text, max_chars) + "\n>>>")
    return "\n\n".join(parts)


def parse_reply(text: str) -> Any:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    return json.loads(text)


class GeminiClient:
    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        max_calls: int = 40,
        min_interval: float = 7.0,
        max_input_chars: int = 12000,
        timeout: float = 60,
        session: Optional[requests.Session] = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.api_key = api_key
        self.model = model
        self.max_calls = max_calls
        self.min_interval = min_interval
        self.max_input_chars = max_input_chars
        self.timeout = timeout
        self.session = session or requests.Session()
        self.sleep = sleep
        self.clock = clock
        self.calls = 0
        self.failures = 0
        self.disabled_reason: Optional[str] = None
        self._last_call: Optional[float] = None

    @classmethod
    def from_env(cls, **kwargs) -> Optional["GeminiClient"]:
        key = (os.environ.get("GEMINI_API_KEY") or "").strip()
        if not key or key == PLACEHOLDER_KEY:
            return None
        model = (os.environ.get("GEMINI_MODEL") or "").strip() or kwargs.pop("model", DEFAULT_MODEL)
        kwargs.pop("model", None)
        return cls(key, model=model, **kwargs)

    @property
    def available(self) -> bool:
        return self.disabled_reason is None and self.calls < self.max_calls

    def _throttle(self) -> None:
        if self._last_call is not None:
            wait = self.min_interval - (self.clock() - self._last_call)
            if wait > 0:
                self.sleep(wait)
        self._last_call = self.clock()

    def _call(self, prompt: str) -> str:
        if not self.available:
            raise AIUnavailable(self.disabled_reason or "AI call cap reached")
        self._throttle()
        self.calls += 1
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json", "maxOutputTokens": 2048},
        }
        try:
            resp = self.session.post(
                API_URL.format(model=self.model),
                headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
                json=body,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise AIUnavailable(f"network error: {type(exc).__name__}") from exc
        if resp.status_code == 429:
            self.disabled_reason = "Gemini quota or rate limit reached (HTTP 429)"
            raise AIUnavailable(self.disabled_reason)
        if resp.status_code in (400, 401, 403, 404):
            # Bad key or unknown model: every later call would fail the same way.
            self.disabled_reason = f"Gemini rejected the request (HTTP {resp.status_code}); check GEMINI_API_KEY / GEMINI_MODEL"
            raise AIUnavailable(self.disabled_reason)
        if resp.status_code >= 400:
            raise AIUnavailable(f"Gemini HTTP {resp.status_code}")
        try:
            data = resp.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise AIUnavailable("unexpected Gemini response shape") from exc

    def extract(self, raw: RawItem, known: Optional[dict] = None) -> Optional[dict]:
        """Return validated fields, or None so the caller falls back to rules.

        One retry is made when the reply is not valid JSON or fails validation."""
        prompt = build_prompt(raw, self.max_input_chars, known)
        for attempt in (1, 2):
            try:
                reply = self._call(prompt)
            except AIUnavailable as exc:
                log.info("AI unavailable for %s: %s", raw.id, exc)
                self.failures += 1
                return None
            try:
                cleaned, errors = validate(parse_reply(reply))
            except (ValueError, TypeError) as exc:
                cleaned, errors = None, [f"invalid JSON: {exc}"]
            if cleaned is not None:
                return cleaned
            log.info("AI reply for %s failed validation (attempt %d): %s", raw.id, attempt, errors[:3])
            prompt = (
                build_prompt(raw, self.max_input_chars, known)
                + "\n\nYour previous reply was rejected because: "
                + "; ".join(errors[:5])
                + ". Reply again with one valid JSON object only."
            )
        self.failures += 1
        return None
