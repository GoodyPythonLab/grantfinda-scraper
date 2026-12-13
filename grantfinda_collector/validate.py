"""Validate the published files: python -m grantfinda_collector.validate docs

Exit code 1 (and a list of problems) if anything the app relies on is wrong."""

from __future__ import annotations

import json
import os
import re
import sys

from .models import APPLICANT_TYPES, FIELDS, FUNDING_MODELS, OPPORTUNITY_TYPES, SCOPES, SECTORS, VERIFICATION_LEVELS
from .output import SAMPLE_APP_CONFIG

DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def check_item(item: dict) -> list[str]:
    p = []
    if list(item.keys()) != list(FIELDS):
        p.append("fields missing, extra or out of order")
    req_str = ("id", "title", "summary", "source", "posted_at", "updated_at", "country")
    for k in req_str:
        if not isinstance(item.get(k), str) or not item.get(k):
            p.append(f"{k} must be a non-empty string")
    enums = {
        "opportunity_type": OPPORTUNITY_TYPES,
        "scope": SCOPES,
        "funding_model": FUNDING_MODELS,
        "verification": VERIFICATION_LEVELS,
    }
    for k, allowed in enums.items():
        if item.get(k) not in allowed:
            p.append(f"{k}={item.get(k)!r} not allowed")
    for k, allowed in (("sectors", SECTORS), ("applicant_types", APPLICANT_TYPES)):
        v = item.get(k)
        if not isinstance(v, list) or any(x not in allowed for x in v):
            p.append(f"{k} invalid")
    for k in ("eligible_countries", "eligibility_points", "red_flags"):
        if not isinstance(item.get(k), list) or not all(isinstance(x, str) for x in item[k]):
            p.append(f"{k} must be a list of strings")
    if len(item.get("eligibility_points") or []) > 4:
        p.append("more than 4 eligibility points")
    if any(c != "ALL" and not re.fullmatch(r"[A-Z]{2}", c) for c in item.get("eligible_countries") or []):
        p.append("eligible_countries must be ISO alpha-2 codes or ALL")
    for k in ("nigerians_eligible", "application_fee"):
        if item.get(k) not in (True, False, None):
            p.append(f"{k} must be true, false or null")
    if item.get("nigerians_eligible") is False:
        p.append("nigerians_eligible false must not be published")
    if not isinstance(item.get("rolling"), bool):
        p.append("rolling must be boolean")
    for k in ("amount_min", "amount_max"):
        v = item.get(k)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0):
            p.append(f"{k} must be a non-negative number or null")
    if (item.get("amount_min") or item.get("amount_max")) and not item.get("currency"):
        p.append("amount without currency")
    if item.get("deadline") is not None and not DATE.match(str(item["deadline"])):
        p.append("deadline must be YYYY-MM-DD or null")
    for k in ("posted_at", "updated_at"):
        if item.get(k) and not TS.match(item[k]):
            p.append(f"{k} must be YYYY-MM-DDTHH:MM:SSZ")
    for k in ("official_url", "source_url"):
        v = item.get(k)
        if v is not None and not re.match(r"^https?://", v):
            p.append(f"{k} must be an http(s) URL or null")
    if item.get("verification") == "verified" and not item.get("official_url"):
        p.append("verified item without official_url")
    return p


def check_feed(path: str) -> tuple[list[str], dict]:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    p = []
    for k in ("updated_at", "count", "next", "items"):
        if k not in data:
            p.append(f"missing key {k}")
    if not isinstance(data.get("items"), list):
        return p + ["items must be a list"], data
    if data.get("count") != len(data["items"]):
        p.append("count does not match number of items")
    for item in data["items"]:
        for problem in check_item(item):
            p.append(f"{item.get('id')}: {problem}")
    return p, data


def validate_docs(docs: str) -> list[str]:
    problems: list[str] = []
    seen_ids: set[str] = set()
    name, pages = "latest.json", set()
    total_items = 0
    while name:
        path = os.path.join(docs, name)
        if not os.path.exists(path):
            problems.append(f"{name}: missing (linked from previous page)")
            break
        if name in pages:
            problems.append(f"{name}: page loop")
            break
        pages.add(name)
        p, data = check_feed(path)
        problems += [f"{name}: {x}" for x in p]
        for item in data.get("items", []):
            if item.get("id") in seen_ids:
                problems.append(f"{name}: duplicate id {item.get('id')}")
            seen_ids.add(item.get("id"))
        total_items += len(data.get("items", []))
        name = data.get("next")
    for f in os.listdir(docs):
        if re.fullmatch(r"page-\d+\.json", f) and f not in pages:
            problems.append(f"{f}: orphan page file")
    if total_items > 2000:
        problems.append(f"{total_items} items exceed the 2,000 cap")
    cs = os.path.join(docs, "closing-soon.json")
    if os.path.exists(cs):
        p, data = check_feed(cs)
        problems += [f"closing-soon.json: {x}" for x in p]
        for item in data.get("items", []):
            if item.get("id") not in seen_ids:
                problems.append(f"closing-soon.json: {item.get('id')} not in the main feed")
    else:
        problems.append("closing-soon.json missing")
    cfg = os.path.join(docs, "config.json")
    if os.path.exists(cfg):
        with open(cfg, encoding="utf-8") as fh:
            data = json.load(fh)
        missing = set(SAMPLE_APP_CONFIG) - set(data)
        if missing:
            problems.append(f"config.json: missing keys {sorted(missing)} (warning only if intended)")
    else:
        problems.append("config.json missing")
    return problems


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    docs = argv[0] if argv else "docs"
    problems = validate_docs(docs)
    if problems:
        print(f"{len(problems)} problem(s) in {docs}:")
        for p in problems[:200]:
            print(" -", p)
        return 1
    print(f"{docs}: all JSON files valid")
    return 0


if __name__ == "__main__":
    sys.exit(main())
