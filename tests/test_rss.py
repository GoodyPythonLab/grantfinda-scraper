from grantfinda_collector.sources import rss
from grantfinda_collector.sources.rss import entry_is_relevant, find_official_link, parse_feed

from conftest import FakeResponse, read_fixture

FEED = "https://aggregator.example/feed/"
ARTICLE = "https://aggregator.example/greenfield-agritech-grant-2027/"
PITCH = "https://aggregator.example/lagos-creative-pitch-2027/"
SOURCE = {"name": "Sample aggregator", "type": "rss", "url": FEED, "site": "https://aggregator.example/", "options": {"max_items": 10}}


def test_parse_feed():
    entries = parse_feed(read_fixture("aggregator_feed.xml", "rb"))
    assert len(entries) == 4
    first = entries[0]
    assert first["title"].startswith("Greenfield Agritech Grant 2027")
    assert first["published"] == "2026-12-11T09:30:00Z"
    assert first["categories"] == ["Grants", "Entrepreneurship"]
    assert "<p>" not in first["summary"]


def test_relevance_filter():
    assert entry_is_relevant("Greenfield Agritech Grant 2027", ["Grants"])
    assert not entry_is_relevant("Regional Management Trainee Program 2027 for MBA graduates", ["Jobs"])
    assert not entry_is_relevant("Global Youth Conference 2027 (Fully Funded)", ["Conferences"])
    assert entry_is_relevant("Lagos Creative Pitch Competition 2027", ["Competitions"])


def test_official_link_skips_social_and_own_domain():
    html = read_fixture("aggregator_article.html")
    assert find_official_link(html, ARTICLE, "aggregator.example") == "https://www.greenfieldfoundation.org/agritech-grant"


def test_collect_filters_premium_and_jobs_and_finds_official_page(ctx_factory):
    ctx, fetcher = ctx_factory(
        {
            FEED: FakeResponse(read_fixture("aggregator_feed.xml"), headers={"Content-Type": "application/rss+xml"}),
            ARTICLE: FakeResponse(read_fixture("aggregator_article.html")),
            PITCH: FakeResponse("<html><body><article><p>Pitch event for Nigerian creatives.</p></article></body></html>"),
        }
    )
    raws = rss.collect(SOURCE, ctx)
    titles = [r.title for r in raws]
    assert len(raws) == 2
    assert not any("Premium" in t or "Trainee" in t for t in titles)
    # the premium URL is never requested
    assert not any("premium" in url for _, url, _ in fetcher.calls)
    grant = raws[0]
    assert grant.source_kind == "aggregator"
    assert grant.official_url == "https://www.greenfieldfoundation.org/agritech-grant"
    assert "15 January 2027" in grant.text
    assert grant.posted_at == "2026-12-11T09:30:00Z"
    pitch = raws[1]
    assert pitch.official_url is None


def test_known_entries_are_not_refetched(ctx_factory):
    ctx, fetcher = ctx_factory(
        {FEED: FakeResponse(read_fixture("aggregator_feed.xml"))}, is_known=lambda _i, _h: True
    )
    raws = rss.collect(SOURCE, ctx)
    assert all(r.unchanged for r in raws)
    assert [c[1] for c in fetcher.calls] == [FEED]


def test_article_budget_respected(ctx_factory):
    ctx, fetcher = ctx_factory({FEED: FakeResponse(read_fixture("aggregator_feed.xml"))}, pages=0)
    raws = rss.collect(SOURCE, ctx)
    assert len(raws) == 2
    assert [c[1] for c in fetcher.calls] == [FEED]  # no article pages when the page cap is used up


def test_job_links_are_dropped():
    assert rss.JOB_LINK.search("https://careersearch.stanford.edu/hcmUI/CandidateExperience/en/sites/Stanford/job/201981")
    assert rss.JOB_LINK.search("https://boards.greenhouse.io/acme/jobs/1")
    assert not rss.JOB_LINK.search("https://www.greenfieldfoundation.org/agritech-grant")
