import json
import os

from grantfinda_collector.pipeline import Pipeline, summarise_sources
from grantfinda_collector.sources import eu_portal

from conftest import TODAY, FakeFetcher, FakeResponse, base_config, load_json, read_fixture

WATCH = "https://www.examplefoundation.org/programme"
CLOSED = "https://www.examplefund.org/"
FEED = "https://aggregator.example/feed/"
ARTICLE = "https://aggregator.example/greenfield-agritech-grant-2027/"


def sources(tmp_path):
    subs = tmp_path / "submissions.json"
    subs.write_text(json.dumps({"items": [
        {"title": "FG ₦50,000 Grant for All Nigerians", "summary": read_fixture("scam_page.txt"),
         "official_url": "https://fg-grants-nigeria.blogspot.com/apply"},
        {"title": "Abuja Women in Tech Grant", "funder": "Abuja Tech Hub", "official_url": "https://abujatechhub.org/grant",
         "eligible_countries": ["NG"], "deadline": "2027-01-20", "amount_max": 1000000, "currency": "NGN",
         "summary": "Grants for women-led tech startups in Abuja."},
    ]}), encoding="utf-8")
    return [
        {"name": "EU", "type": "eu_portal", "url": eu_portal.SEARCH_URL, "options": {"queries": ["Africa"]}},
        {"name": "Example Foundation", "type": "watchlist", "url": WATCH, "funder": "Example Foundation", "scope": "africa",
         "opportunity_type": "grant"},
        {"name": "Example Fund", "type": "watchlist", "url": CLOSED, "funder": "Example Fund"},
        {"name": "Broken site", "type": "watchlist", "url": "https://broken.example/"},
        {"name": "Aggregator", "type": "rss", "url": FEED, "site": "https://aggregator.example/"},
        {"name": "Submissions", "type": "submissions", "url": str(subs)},
        {"name": "Disabled", "type": "watchlist", "url": "https://never.example/", "enabled": False},
    ]


def routes(watch_fixture="watch_page_v1.html"):
    return {
        eu_portal.SEARCH_URL: FakeResponse(json_data=load_json("eu_search.json")),
        WATCH: FakeResponse(read_fixture(watch_fixture)),
        CLOSED: FakeResponse(read_fixture("watch_page_closed.html")),
        FEED: FakeResponse(read_fixture("aggregator_feed.xml")),
        ARTICLE: FakeResponse(read_fixture("aggregator_article.html")),
        "https://aggregator.example/lagos-creative-pitch-2027/": FakeResponse("<html><body><article><p>Pitch event for Nigerian creatives with ₦10 million in prizes. Deadline: 20 December 2026.</p></article></body></html>"),
    }


def run(tmp_path, fetcher, ai=None, now="2026-12-13T09:00:00Z"):
    cfg = base_config(sources(tmp_path))
    p = Pipeline(cfg, str(tmp_path / "docs"), str(tmp_path / "state.json"), fetcher, ai=ai, today=TODAY, now=now)
    return p.run()


def test_full_run_without_ai(tmp_path):
    fetcher = FakeFetcher(routes())
    result = run(tmp_path, fetcher)
    rep = summarise_sources(result["sources"])
    assert rep["Broken site"]["error"]  # failing source reported...
    assert rep["EU"]["kept"] == 4  # ...and the rest of the run still completed
    assert "Disabled" not in rep
    assert rep["Example Fund"]["dropped"] == {"rules: no open call detected on page": 1}
    items = {i["title"]: i for i in result["items"]}
    watch = next(i for i in result["items"] if i["source"] == "Example Foundation")
    assert watch["verification"] == "verified" and watch["deadline"] == "2027-03-01" and watch["red_flags"] == []
    assert watch["application_fee"] is False
    scam = items["FG ₦50,000 Grant for All Nigerians"]
    assert scam["verification"] == "unconfirmed" and len(scam["red_flags"]) >= 4
    agg = next(i for i in result["items"] if i["source"] == "Aggregator" and "Greenfield" in i["title"])
    assert agg["verification"] == "listed" and agg["official_url"].startswith("https://www.greenfieldfoundation.org")
    # aggregator text is never copied: the summary is our template
    assert agg["summary"].startswith("Greenfield Foundation")
    assert agg["summary"] != read_fixture("aggregator_feed.xml")
    docs = tmp_path / "docs"
    assert {"latest.json", "closing-soon.json", "config.json", ".nojekyll"} <= set(os.listdir(docs))
    closing = json.loads((docs / "closing-soon.json").read_text(encoding="utf-8"))
    assert [i["title"] for i in closing["items"]] == ["Lagos Creative Pitch Competition 2027 (₦10 million prize)"]
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["items"]["wl-" + __import__("hashlib").sha1(WATCH.encode()).hexdigest()[:12]]["hash"]


def test_second_run_only_processes_changed_pages(tmp_path):
    run(tmp_path, FakeFetcher(routes()))
    latest1 = (tmp_path / "docs" / "latest.json").read_bytes()

    # Same content (only volatile footer changed): nothing processed again, identical output.
    r2 = run(tmp_path, FakeFetcher(routes("watch_page_v1_noise.html")), now="2026-12-13T15:00:00Z")
    rep = summarise_sources(r2["sources"])
    assert rep["Example Foundation"]["processed"] == 0 and rep["Example Foundation"]["reused"] == 1
    assert rep["EU"]["processed"] == 0
    assert (tmp_path / "docs" / "latest.json").read_bytes() == latest1

    # Real change on the watched page: processed again, new values published.
    r3 = run(tmp_path, FakeFetcher(routes("watch_page_v2.html")), now="2026-12-13T21:00:00Z")
    rep = summarise_sources(r3["sources"])
    assert rep["Example Foundation"]["processed"] == 1
    watch = next(i for i in r3["items"] if i["source"] == "Example Foundation")
    assert watch["deadline"] == "2027-03-15" and watch["amount_max"] == 7500
    assert watch["updated_at"] == "2026-12-13T21:00:00Z"


class FakeAI:
    """Mocked Gemini: says the closed page has no call, returns full data for the watched page."""

    def __init__(self, max_calls=40):
        self.calls = 0
        self.max_calls = max_calls
        self.disabled_reason = None
        self.seen = []

    @property
    def available(self):
        return self.calls < self.max_calls

    def extract(self, raw, known=None):
        self.calls += 1
        self.seen.append(raw.id)
        if raw.source == "Example Fund":
            return {"is_open_opportunity": False}
        if raw.source == "Example Foundation":
            data = json.loads(load_json("gemini_ok.json")["candidates"][0]["content"]["parts"][0]["text"])
            from grantfinda_collector.ai import validate

            return validate(data)[0]
        return None  # e.g. AI failure: rules fallback


def test_run_with_mocked_ai_prioritises_text_sources(tmp_path):
    ai = FakeAI(max_calls=3)
    result = run(tmp_path, FakeFetcher(routes()), ai=ai)
    assert ai.calls == 3
    # watchlist pages are sent to the AI before API items
    assert ai.seen[0].startswith("wl-") and ai.seen[1].startswith("wl-")
    watch = next(i for i in result["items"] if i["source"] == "Example Foundation")
    assert watch["summary"].startswith("Seed funding")
    rep = summarise_sources(result["sources"])
    assert rep["Example Fund"]["dropped"] == {"AI: no open funding call on this page": 1}


def test_rules_items_get_ai_on_a_later_run(tmp_path):
    run(tmp_path, FakeFetcher(routes()))  # no key: everything rule-based
    ai = FakeAI(max_calls=2)
    run(tmp_path, FakeFetcher(routes()), ai=ai, now="2026-12-13T15:00:00Z")
    assert ai.calls == 2  # unchanged items are re-sent to AI, within the cap


def test_published_files_pass_validation(tmp_path):
    from grantfinda_collector.validate import validate_docs

    run(tmp_path, FakeFetcher(routes()))
    assert validate_docs(str(tmp_path / "docs")) == []


def test_items_removed_at_merge_are_not_reprocessed(tmp_path):
    past = load_json("eu_search.json")
    # make every EU call close in the past
    for r in past["results"]:
        r["metadata"]["deadlineDate"] = ["2026-01-10T00:00:00.000+0000"]
    rts = routes()
    rts[eu_portal.SEARCH_URL] = FakeResponse(json_data=past)
    r1 = run(tmp_path, FakeFetcher(rts))
    rep1 = summarise_sources(r1["sources"])
    assert rep1["EU"]["kept"] == 0 and rep1["EU"]["dropped"].get("deadline passed") == 4
    r2 = run(tmp_path, FakeFetcher(rts), now="2026-12-13T15:00:00Z")
    rep2 = summarise_sources(r2["sources"])
    assert rep2["EU"]["processed"] == 0 and rep2["EU"]["reused"] == 5
