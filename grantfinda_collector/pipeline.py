"""One collection run: sources -> change detection -> enrichment -> merge -> docs/ + data/state.json."""

from __future__ import annotations

import json
import logging
import os
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from . import merge, output
from .ai import GeminiClient
from .config import enabled_sources, official_domains
from .enrich import build_item, is_opportunity
from .http import PoliteFetcher
from .models import RawItem
from .sources import COLLECTORS, TIERS
from .sources.base import PageBudget, SourceContext

log = logging.getLogger(__name__)

# Text-only sources gain most from AI, so they get the AI budget first.
AI_PRIORITY = {"watchlist": 0, "aggregator": 1, "submission": 2, "api": 3}


@dataclass
class SourceReport:
    name: str
    type: str
    raw: int = 0
    reused: int = 0
    processed: int = 0
    dropped: Counter = field(default_factory=Counter)
    kept: int = 0
    error: Optional[str] = None


def load_state(path: str) -> dict:
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                data.setdefault("items", {})
                return data
        except (OSError, ValueError) as exc:
            log.warning("state file unreadable (%s): starting fresh", exc)
    return {"version": 1, "items": {}}


def save_state(path: str, state: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    content = json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            if fh.read() == content:
                return
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)


class Pipeline:
    def __init__(
        self,
        cfg: dict,
        docs_dir: str,
        state_path: str,
        fetcher: PoliteFetcher,
        ai: Optional[GeminiClient] = None,
        today: Optional[date] = None,
        now: Optional[str] = None,
        base_dir: str = ".",
        only: Optional[list[str]] = None,
    ):
        self.cfg = cfg
        self.docs_dir = docs_dir
        self.state_path = state_path
        self.fetcher = fetcher
        self.ai = ai
        dt = datetime.now(timezone.utc).replace(microsecond=0)
        self.now = now or dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        self.today = today or date.fromisoformat(self.now[:10])
        self.base_dir = base_dir
        self.only = only
        self.limits = cfg["limits"]
        self.state = load_state(state_path)
        self.previous = output.load_previous(docs_dir)
        self.official_domains = official_domains(cfg)
        self.retry_reserved: set[str] = set()
        self.retry_budget = ai.max_calls if ai else 0
        self.reports: list[SourceReport] = []

    # ---- change detection -------------------------------------------------
    def _wants_ai_retry(self, st: dict) -> bool:
        return bool(self.ai and self.ai.available and st.get("enriched") == "rules")

    def is_known(self, item_id: str, content_hash: str) -> bool:
        """True when the item was processed before with this exact content and its result is still available."""
        if item_id in self.retry_reserved:
            return False
        st = self.state["items"].get(item_id)
        if not st or st.get("hash") != content_hash:
            return False
        if not st.get("dropped") and item_id not in self.previous:
            return False  # result lost (e.g. new docs folder): process again
        if self._wants_ai_retry(st) and self.retry_budget > 0:
            self.retry_budget -= 1
            self.retry_reserved.add(item_id)  # processed with rules last time: give AI a chance
            return False
        return True

    def _touch(self, item_id: str, raw: RawItem) -> dict:
        st = self.state["items"].setdefault(item_id, {"first_seen": self.today.isoformat()})
        st["last_seen"] = self.today.isoformat()
        st["source"] = raw.source
        if raw.content_hash:
            st["hash"] = raw.content_hash
        return st

    # ---- run ----------------------------------------------------------------
    def collect(self) -> list[tuple[RawItem, SourceReport]]:
        ctx = SourceContext(
            fetcher=self.fetcher,
            today=self.today,
            budget=PageBudget(int(self.limits["max_pages_per_run"])),
            is_known=self.is_known,
            official_domains=self.official_domains,
            base_dir=self.base_dir,
        )
        sources = enabled_sources(self.cfg)
        if self.only:
            sources = [s for s in sources if s["name"] in self.only or s["type"] in self.only]
        sources.sort(key=lambda s: TIERS.get(s["type"], 9))
        out = []
        for source in sources:
            rep = SourceReport(source["name"], source["type"])
            self.reports.append(rep)
            try:
                raws = COLLECTORS[source["type"]](source, ctx)
            except Exception as exc:  # one failing source never stops the run
                rep.error = f"{type(exc).__name__}: {exc}"
                log.warning("source %s failed: %s", source["name"], rep.error)
                continue
            rep.raw = len(raws)
            out.extend((r, rep) for r in raws)
        return out

    def run(self) -> dict:
        collected = self.collect()
        current: dict[str, dict] = {}
        produced_by: dict[str, SourceReport] = {}
        to_process: list[tuple[RawItem, SourceReport]] = []

        for raw, rep in collected:
            raw.compute_hash()
            if raw.unchanged or (not raw.drop_reason and self.is_known(raw.id, raw.content_hash)):
                st = self._touch(raw.id, raw)
                rep.reused += 1
                if not st.get("dropped") and raw.id in self.previous:
                    current[raw.id] = self.previous[raw.id]
                    produced_by[raw.id] = rep
                continue
            if raw.drop_reason:
                st = self._touch(raw.id, raw)
                st.update({"dropped": raw.drop_reason, "enriched": "source"})
                rep.dropped[raw.drop_reason] += 1
                continue
            to_process.append((raw, rep))

        to_process.sort(key=lambda p: (AI_PRIORITY.get(p[0].source_kind, 9), p[0].id))
        for raw, rep in to_process:
            rep.processed += 1
            ai_result = None
            if self.ai and self.ai.available:
                ai_result = self.ai.extract(raw, known={k: v for k, v in raw.hard.items() if v is not None})
            ok, reason = is_opportunity(raw, ai_result)
            st = self._touch(raw.id, raw)
            st["enriched"] = "ai" if ai_result is not None else "rules"
            if not ok:
                st["dropped"] = reason
                rep.dropped[reason] += 1
                current.pop(raw.id, None)
                continue
            st.pop("dropped", None)
            item = build_item(raw, ai_result, self.now, self.official_domains, self.previous.get(raw.id))
            prev = self.previous.get(raw.id)
            if prev and _same_content(prev, item):
                item["updated_at"] = prev["updated_at"]
            current[raw.id] = item
            produced_by[raw.id] = rep

        # Items from earlier runs that no source returned this time stay until pruned,
        # unless their source was removed or disabled in config.
        active = {s["name"] for s in enabled_sources(self.cfg)}
        for item_id, item in self.previous.items():
            if item_id not in current and item.get("source") in active and not self.state["items"].get(item_id, {}).get("dropped"):
                current[item_id] = item

        last_seen = {k: v.get("last_seen", "") for k, v in self.state["items"].items()}
        final = merge.finalise(list(current.values()), self.today, last_seen, self.limits)
        # Remember items that can never be published with this content (past deadline, not open
        # to Nigerians), so they are not processed again (and AI calls are not spent) until they change.
        published = {i["id"] for i in final}
        for item_id, item in current.items():
            if item_id in published or item_id not in self.state["items"]:
                continue
            reason = None
            if item.get("deadline") and item["deadline"] < self.today.isoformat():
                reason = "deadline passed"
            elif item.get("nigerians_eligible") is False:
                reason = "not open to Nigerians"
            if reason:
                self.state["items"][item_id]["dropped"] = reason
                rep = produced_by.get(item_id)
                if rep:
                    rep.dropped[reason] += 1
        for item in final:
            rep = produced_by.get(item["id"])
            if rep:
                rep.kept += 1
        closing = merge.closing_soon(final, self.today, int(self.limits["closing_soon_days"]))
        written = output.write_feed(self.docs_dir, final, closing, self.now, int(self.limits["page_size"]))
        created_config = output.ensure_app_config(self.docs_dir)
        self._forget_old_state()
        save_state(self.state_path, self.state)
        return {
            "items": final,
            "closing_soon": closing,
            "files": written,
            "created_config": created_config,
            "sources": self.reports,
            "ai_calls": self.ai.calls if self.ai else 0,
            "ai_disabled_reason": self.ai.disabled_reason if self.ai else "no GEMINI_API_KEY",
            "pages_fetched": self.fetcher.requests_made,
        }

    def _forget_old_state(self) -> None:
        cutoff = (self.today - timedelta(days=int(self.limits.get("state_forget_days", 180)))).isoformat()
        items = self.state["items"]
        for k in [k for k, v in items.items() if v.get("last_seen", "") < cutoff]:
            del items[k]
        self.state["items"] = dict(sorted(items.items()))


def _same_content(a: dict, b: dict) -> bool:
    skip = {"updated_at", "posted_at"}
    return all(a.get(k) == b.get(k) for k in set(a) | set(b) if k not in skip)


def summarise_sources(reports: list[SourceReport]) -> dict[str, dict]:
    out: dict[str, dict] = defaultdict(dict)
    for r in reports:
        out[r.name] = {
            "type": r.type,
            "raw": r.raw,
            "reused": r.reused,
            "processed": r.processed,
            "dropped": dict(r.dropped),
            "kept": r.kept,
            "error": r.error,
        }
    return dict(out)
