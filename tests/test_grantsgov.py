from grantfinda_collector.sources import grantsgov
from grantfinda_collector.sources.grantsgov import (
    DETAIL_URL,
    SEARCH_URL,
    build_raw,
    embassy_country,
    foreign_eligibility,
)

from conftest import TODAY, FakeResponse, load_json


def hit(opp_id, agency="HHS-CDC-GHC", close="", status="posted", open_date="09/21/2026", title="Test opportunity"):
    return {
        "id": str(opp_id), "number": f"N-{opp_id}", "title": title, "agencyCode": agency, "agency": "Agency",
        "openDate": open_date, "closeDate": close, "oppStatus": status, "docType": "synopsis",
    }


def test_search_fixture_parses():
    data = load_json("grantsgov_search.json")
    hits = data["data"]["oppHits"]
    assert len(hits) == 6
    assert {"id", "title", "agencyCode", "closeDate"} <= set(hits[0])


def test_unrestricted_synopsis_is_kept_with_amounts_and_deadline():
    detail = load_json("grantsgov_fetch_363912.json")["data"]
    raw = build_raw("Grants.gov", hit(363912, agency="DOS-GHSD", close="02/14/2027", title="Advancing Global Health"), detail, TODAY)
    assert raw.drop_reason is None
    assert raw.id == "gg-363912"
    assert raw.hard["deadline"] == "2027-02-14"
    assert raw.hard["amount_max"] == 250000000
    assert raw.hard["amount_min"] == 500000
    assert raw.hard["currency"] == "USD"
    assert raw.official_url == "https://www.grants.gov/search-results-detail/363912"
    assert raw.source_kind == "api"


def test_us_only_eligibility_is_dropped():
    # 334092: "U.S. Public and private higher education institutions" only.
    detail = load_json("grantsgov_fetch_334092.json")["data"]
    raw = build_raw("Grants.gov", hit(334092, agency="HHS-X", status="forecasted", open_date="06/10/2021"), detail, TODAY)
    assert raw.drop_reason is not None


def test_embassy_programme_for_other_country_is_dropped():
    detail = load_json("grantsgov_fetch_363912.json")["data"]
    raw = build_raw("Grants.gov", hit(1, agency="DOS-ZWE"), detail, TODAY)
    assert raw.drop_reason == "US embassy programme for ZW only"


def test_embassy_nigeria_is_kept_as_nigeria_scope():
    detail = load_json("grantsgov_fetch_363912.json")["data"]
    raw = build_raw("Grants.gov", hit(2, agency="DOS-NGA", close="01/31/2027"), detail, TODAY)
    assert raw.drop_reason is None
    assert raw.hard["eligible_countries"] == ["NG"]
    assert raw.hard["scope"] == "nigeria"
    assert raw.hard["nigerians_eligible"] is True


def test_forecast_has_no_deadline_but_mentions_estimate():
    detail = load_json("grantsgov_fetch_363591.json")["data"]
    raw = build_raw("Grants.gov", hit(363591, status="forecasted", open_date="08/14/2026"), detail, TODAY)
    assert raw.drop_reason is None
    assert raw.hard["deadline"] is None
    assert "2027-02-12" in raw.hard["how_to_apply"]
    assert "not open yet" in raw.hard["how_to_apply"]


def test_placeholder_close_date_is_ignored_and_stale_items_dropped():
    detail = load_json("grantsgov_fetch_363912.json")["data"]
    # 2099 placeholder + recent posting date -> kept with no deadline
    detail = {"synopsis": dict(detail["synopsis"], responseDateStr=None, postingDateStr="2026-09-21-00-00-00")}
    raw = build_raw("Grants.gov", hit(3, close="01/01/2099"), detail, TODAY)
    assert raw.drop_reason is None and raw.hard["deadline"] is None
    # no close date and posted long ago -> stale
    old = {"synopsis": dict(detail["synopsis"], postingDateStr="2021-01-05-00-00-00")}
    raw = build_raw("Grants.gov", hit(4, close="", open_date="01/05/2021"), old, TODAY)
    assert "posted more than" in raw.drop_reason


def test_foreign_eligibility_rules():
    assert foreign_eligibility(["25"], "Non-domestic (non-U.S.) Entities (Foreign Institutions) are eligible to apply.")[0] is True
    assert foreign_eligibility(["99"], "Non-domestic (non-U.S.) Entities (Foreign Institutions) are not eligible to apply.")[0] is False
    assert foreign_eligibility(["99"], "Please see APS instructions for eligibility criteria.") == (True, None, "unrestricted")
    assert foreign_eligibility(["99"], "Applicants must be U.S.-based nonprofit organizations.")[0] is False
    assert foreign_eligibility(["12", "13"], "")[0] is False
    assert foreign_eligibility(["25"], "Public International Organizations and foreign NGOs may apply.")[0] is True


def test_embassy_country_codes():
    assert embassy_country("DOS-NGA") == "NG"
    assert embassy_country("DOS-ZWE") == "ZW"
    assert embassy_country("DOS-GHSD") is None
    assert embassy_country("DOS-DRL") is None
    assert embassy_country("HHS-CDC") is None


def test_collect_dedupes_queries_and_skips_known(ctx_factory):
    search = load_json("grantsgov_search.json")
    detail = load_json("grantsgov_fetch_363591.json")
    known_hash = grantsgov.hit_hash(search["data"]["oppHits"][0])

    def is_known(item_id, h):
        return item_id == "gg-334092" and h == known_hash

    ctx, fetcher = ctx_factory(
        {SEARCH_URL: FakeResponse(json_data=search), DETAIL_URL: FakeResponse(json_data=detail)}, is_known=is_known
    )
    src = {"name": "Grants.gov", "type": "grantsgov", "url": SEARCH_URL, "options": {"queries": [{"keyword": "A"}, {"keyword": "B"}]}}
    raws = grantsgov.collect(src, ctx)
    assert len(raws) == 6  # same hits returned by both queries are merged
    unchanged = [r for r in raws if r.unchanged]
    assert [r.id for r in unchanged] == ["gg-334092"]
    detail_calls = [c for c in fetcher.calls if c[1] == DETAIL_URL]
    assert len(detail_calls) == 5  # no detail request for the known item


def test_api_calls_skip_robots_check(ctx_factory):
    search = load_json("grantsgov_search.json")
    ctx, fetcher = ctx_factory({SEARCH_URL: FakeResponse(json_data=search), DETAIL_URL: FakeResponse(json_data=load_json("grantsgov_fetch_363591.json"))})
    grantsgov.collect({"name": "G", "type": "grantsgov", "url": SEARCH_URL, "options": {"queries": [{"keyword": "A"}]}}, ctx)
    assert all(kw.get("check_robots") is False for _, _, kw in fetcher.calls)


def test_unrestricted_without_international_focus_is_dropped():
    detail = load_json("grantsgov_fetch_363912.json")["data"]
    us_only_topic = {"synopsis": dict(detail["synopsis"], synopsisDesc="Research on bluefin tuna stocks in the Gulf of Mexico.")}
    raw = build_raw("Grants.gov", hit(5, close="01/31/2027", title="Bluefin Tuna Research Program"), us_only_topic, TODAY)
    assert raw.drop_reason == "unrestricted but no international focus"
    raw = build_raw("Grants.gov", hit(6, close="01/31/2027", title="Bluefin Tuna Research Program"), us_only_topic, TODAY, require_relevance=False)
    assert raw.drop_reason is None


def test_no_exchange_of_funds_and_country_titles_are_dropped():
    keep, _, reason = foreign_eligibility(["99"], "Non-U.S. organizations may participate on a no-exchange-of-funds basis.")
    assert keep is False and reason == "foreign participants receive no funding"
    detail = load_json("grantsgov_fetch_363912.json")["data"]
    raw = build_raw("Grants.gov", hit(7, agency="DOS-NEA", close="01/31/2027", title="Egypt Annual Program Statement"), detail, TODAY)
    assert raw.drop_reason == "State Department programme for EG only"
    raw = build_raw("Grants.gov", hit(8, agency="DOS-AF", close="01/31/2027", title="Nigeria Public Diplomacy Small Grants"), detail, TODAY)
    assert raw.drop_reason is None and raw.hard["eligible_countries"] == ["NG"]


def test_applicant_type_codes_are_mapped():
    detail = load_json("grantsgov_fetch_363591.json")["data"]
    raw = build_raw("Grants.gov", hit(363591, status="forecasted", open_date="08/14/2026"), detail, TODAY)
    # codes 00-08 government, 06/20 universities, 11-13 nonprofits, 22/23 businesses; 99/25 have no mapping
    assert raw.hard["applicant_types"] == ["government", "ngo", "researcher", "sme"]
