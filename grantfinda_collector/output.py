"""Write docs/latest.json, docs/page-N.json, docs/closing-soon.json and the sample docs/config.json."""

from __future__ import annotations

import glob
import json
import os
import re
from typing import Optional

PAGE_RE = re.compile(r"^page-(\d+)\.json$")

SAMPLE_APP_CONFIG = {
    "ads_master_switch": True,
    "native_enabled": True,
    "native_first_position": 3,
    "native_interval": 8,
    "banner_enabled": True,
    "interstitial_enabled": True,
    "interstitial_every_n_details": 4,
    "interstitial_min_seconds_between": 90,
    "interstitial_max_per_session": 3,
    "app_open_enabled": False,
    "app_open_min_background_seconds": 240,
    "rewarded_enabled": False,
    "min_app_version": "1.0.0",
}


def page_name(n: int) -> str:
    return "latest.json" if n == 1 else f"page-{n}.json"


def render(meta: dict, items: list[dict]) -> str:
    """One item per line: compact for phones, readable in git diffs, byte-stable for the same data."""
    head = json.dumps(meta, ensure_ascii=False, separators=(",", ":"))[:-1]
    if not items:
        return head + ',"items":[]}\n'
    body = ",\n".join(json.dumps(i, ensure_ascii=False, separators=(",", ":")) for i in items)
    return head + ',"items":[\n' + body + "\n]}\n"


def _write(path: str, content: str) -> None:
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            if fh.read() == content:
                return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    os.replace(tmp, path)


def feed_updated_at(items: list[dict], fallback: str) -> str:
    """Newest item change: unchanged data gives an unchanged file."""
    stamps = [i["updated_at"] for i in items if i.get("updated_at")]
    return max(stamps) if stamps else fallback


def write_feed(docs_dir: str, items: list[dict], closing: list[dict], now: str, page_size: int = 300) -> dict[str, int]:
    os.makedirs(docs_dir, exist_ok=True)
    updated = feed_updated_at(items, now)
    pages = [items[i: i + page_size] for i in range(0, len(items), page_size)] or [[]]
    written: dict[str, int] = {}
    for n, chunk in enumerate(pages, start=1):
        nxt = page_name(n + 1) if n < len(pages) else None
        meta = {"updated_at": updated, "count": len(chunk), "total": len(items), "page": n, "pages": len(pages), "next": nxt}
        name = page_name(n)
        _write(os.path.join(docs_dir, name), render(meta, chunk))
        written[name] = len(chunk)
    # Remove page files that are no longer needed.
    for path in glob.glob(os.path.join(docs_dir, "page-*.json")):
        m = PAGE_RE.match(os.path.basename(path))
        if m and int(m.group(1)) > len(pages):
            os.remove(path)
    meta = {"updated_at": feed_updated_at(closing, updated), "count": len(closing), "next": None}
    _write(os.path.join(docs_dir, "closing-soon.json"), render(meta, closing))
    written["closing-soon.json"] = len(closing)
    nojekyll = os.path.join(docs_dir, ".nojekyll")
    if not os.path.exists(nojekyll):
        open(nojekyll, "w").close()
    return written


def ensure_app_config(docs_dir: str) -> bool:
    """Create docs/config.json with sample values. Never overwrites an existing file. Returns True if created."""
    path = os.path.join(docs_dir, "config.json")
    if os.path.exists(path):
        return False
    os.makedirs(docs_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(SAMPLE_APP_CONFIG, fh, indent=2)
        fh.write("\n")
    return True


def load_previous(docs_dir: str) -> dict[str, dict]:
    """Read the published feed back (latest.json and its next pages): it is the item store between runs."""
    items: dict[str, dict] = {}
    name: Optional[str] = "latest.json"
    seen = set()
    while name and name not in seen:
        seen.add(name)
        path = os.path.join(docs_dir, name)
        if not os.path.exists(path):
            break
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            break
        for item in data.get("items", []):
            if isinstance(item, dict) and item.get("id"):
                items[item["id"]] = item
        name = data.get("next")
    return items
