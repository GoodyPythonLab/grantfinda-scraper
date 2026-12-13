"""One module per source type. Each exposes collect(source_config, ctx) -> list[RawItem]."""

from . import eu_portal, grantsgov, rss, submissions, watchlist

COLLECTORS = {
    "grantsgov": grantsgov.collect,
    "eu_portal": eu_portal.collect,
    "watchlist": watchlist.collect,
    "rss": rss.collect,
    "submissions": submissions.collect,
}

TIERS = {"grantsgov": 1, "eu_portal": 1, "watchlist": 2, "rss": 3, "submissions": 4}
