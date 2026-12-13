"""Command line: python -m grantfinda_collector [options]"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import date

from .ai import GeminiClient
from .config import ConfigError, load_config, user_agent
from .http import PoliteFetcher
from .pipeline import Pipeline, summarise_sources

log = logging.getLogger("grantfinda")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="grantfinda_collector", description="Collect funding opportunities for Grant Finda.")
    p.add_argument("--config", default="config/sources.yaml")
    p.add_argument("--docs", default="docs", help="output folder served by GitHub Pages")
    p.add_argument("--state", default="data/state.json")
    p.add_argument("--base-dir", default=".", help="folder that relative source paths (data/submissions.json) are read from")
    p.add_argument("--no-ai", action="store_true", help="rule-based extraction only, even if GEMINI_API_KEY is set")
    p.add_argument("--only", nargs="*", help="run only these source names or types (debugging)")
    p.add_argument("--today", help="override today's date (YYYY-MM-DD), for testing")
    p.add_argument("--report", help="also write the run report as JSON to this path")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    try:
        cfg = load_config(args.config)
    except (OSError, ConfigError) as exc:
        log.error("config error: %s", exc)
        return 2

    f = cfg["fetch"]
    fetcher = PoliteFetcher(
        user_agent(cfg),
        delay_min=float(f["delay_min_seconds"]),
        delay_max=float(f["delay_max_seconds"]),
        timeout=float(f["timeout_seconds"]),
        max_retries=int(f["max_retries"]),
        max_crawl_delay=float(f["max_crawl_delay_seconds"]),
    )
    a = cfg["ai"]
    ai = None
    if not args.no_ai and a.get("enabled", True):
        ai = GeminiClient.from_env(
            model=a["default_model"],
            max_calls=int(a["max_calls_per_run"]),
            min_interval=float(a["min_seconds_between_calls"]),
            max_input_chars=int(a["max_input_chars"]),
        )
    if ai is None:
        log.warning("GEMINI_API_KEY not set (or AI disabled): running rule-based extraction only; summaries will be simpler")
    else:
        log.info("AI extraction on: model %s, at most %d calls this run", ai.model, ai.max_calls)
    log.info("User-Agent: %s", fetcher.user_agent)

    today = date.fromisoformat(args.today) if args.today else None
    pipeline = Pipeline(cfg, args.docs, args.state, fetcher, ai=ai, today=today, base_dir=args.base_dir, only=args.only)
    result = pipeline.run()

    sources = summarise_sources(result["sources"])
    for name, s in sources.items():
        status = f"ERROR {s['error']}" if s["error"] else "ok"
        dropped = sum(s["dropped"].values())
        log.info("%-48s raw=%-3d reused=%-3d processed=%-3d dropped=%-3d kept=%-3d %s", name[:48], s["raw"], s["reused"], s["processed"], dropped, s["kept"], status)
    log.info(
        "%d items published (%d closing soon); files: %s; AI calls: %d; HTTP requests: %d",
        len(result["items"]), len(result["closing_soon"]), result["files"], result["ai_calls"], result["pages_fetched"],
    )
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, "w", encoding="utf-8") as fh:
            json.dump({k: v for k, v in result.items() if k not in ("sources",)} | {"sources": sources}, fh, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
