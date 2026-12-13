from datetime import date

from grantfinda_collector.models import AFRICA_ISO2
from grantfinda_collector.sources import eu_portal
from grantfinda_collector.sources.eu_portal import build_raw, next_deadline, parse_budget

from conftest import TODAY, FakeResponse, load_json


def results():
    return {r["metadata"]["identifier"][0]: r for r in load_json("eu_search.json")["results"]}


def test_africa_calls_are_kept():
    r = results()
    raw = build_raw("EU", r["NDICI-2026-MOBAF"], TODAY)
    assert raw.drop_reason is None
    assert raw.id == "eu-NDICI-2026-MOBAF"
    assert raw.title == "Intra-Africa Academic Mobility Scheme"
    assert raw.hard["deadline"] == "2027-02-02"
    assert raw.hard["nigerians_eligible"] is True
    assert raw.hard["scope"] == "africa"
    assert "NG" in raw.hard["eligible_countries"]
    assert raw.hard["funder"] == "European Commission (NDICI-Global Europe)"
    assert raw.official_url.startswith("https://ec.europa.eu/")
    assert raw.hard["amount_text"] == "Total call budget €24,750,000"


def test_horizon_africa_topic_kept_and_sub_saharan_countries():
    r = results()
    raw = build_raw("EU", r["ERASMUS-YOUTH-2027-CB-SSA"], TODAY)
    assert raw.drop_reason is None
    countries = raw.hard["eligible_countries"]
    assert "NG" in countries and "EG" not in countries and set(countries) <= set(AFRICA_ISO2)
    raw = build_raw("EU", r["HORIZON-CL5-2027-01-D1-11"], TODAY)
    assert raw.drop_reason is None


def test_eu_only_call_is_dropped():
    r = results()
    raw = build_raw("EU", r["DIGITAL-ECCC-2024-DEPLOY-NCC-06-MS-COORDINATION"], TODAY)
    assert raw.drop_reason == "no participation route for Nigerian/African organisations"


def test_cascade_call_uses_call_title():
    r = results()
    raw = build_raw("EU", r["DIGITAL-ECCC-2024-DEPLOY-NCC-06-MS-COORDINATION"], TODAY)
    assert raw.title.startswith("Enhancing the Cybersecurity Capabilities")


def test_next_deadline_picks_upcoming_date():
    vals = ["2026-01-10T00:00:00.000+0000", "2027-04-01T00:00:00.000+0000", "2027-02-01T00:00:00.000+0000"]
    assert next_deadline(vals, date(2026, 12, 13)) == "2027-02-01"
    assert next_deadline(["2025-01-01T00:00:00.000+0000"], date(2026, 12, 13)) == "2025-01-01"
    assert next_deadline([], date(2026, 12, 13)) is None


def test_parse_budget_per_project_range():
    meta = {"budgetOverview": ['{"budgetTopicActionMap":{"1":[{"minContribution":2000000,"maxContribution":3000000,"budgetYearMap":{"2027":"9000000"}}]}}']}
    b = parse_budget(meta)
    assert b == {"amount_min": 2000000.0, "amount_max": 3000000.0, "currency": "EUR", "amount_text": "€2,000,000 – €3,000,000 per project"}


def test_collect_posts_multipart_and_marks_known(ctx_factory):
    data = load_json("eu_search.json")
    first = build_raw("EU", data["results"][0], TODAY)

    ctx, fetcher = ctx_factory(
        {eu_portal.SEARCH_URL: FakeResponse(json_data=data)},
        is_known=lambda i, h: i == first.id and h == first.content_hash,
    )
    raws = eu_portal.collect({"name": "EU", "type": "eu_portal", "url": eu_portal.SEARCH_URL, "options": {"queries": ["Africa"]}}, ctx)
    assert len(raws) == 5
    assert sum(r.unchanged for r in raws) == 1
    method, url, kwargs = fetcher.calls[0]
    assert method == "POST" and kwargs["params"]["apiKey"] == "SEDIA" and "query" in kwargs["files"]


def test_region_specific_topics_for_other_regions_are_dropped():
    r = results()["ERASMUS-YOUTH-2027-CB-SSA"]
    other = {"reference": "x", "url": "u", "summary": "", "metadata": dict(r["metadata"], identifier=["ERASMUS-EDU-2027-CBHE-REGION-2"],
             title=["Capacity Building in Higher Education: Latin America"])}
    assert build_raw("EU", other, TODAY).drop_reason is not None
