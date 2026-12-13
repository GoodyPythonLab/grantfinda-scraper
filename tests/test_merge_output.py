import json
import os
from datetime import date

from grantfinda_collector import merge, output
from grantfinda_collector.models import FIELDS, empty_item, ordered

TODAY = date(2026, 12, 13)


def item(i, title=None, funder="Funder", deadline=None, verification="verified", posted="2026-12-01T00:00:00Z",
         updated="2026-12-13T09:00:00Z", ng=True, rolling=False):
    it = empty_item()
    it.update(id=f"x-{i}", title=title or f"Opportunity {i}", funder=funder, deadline=deadline, verification=verification,
              posted_at=posted, updated_at=updated, nigerians_eligible=ng, rolling=rolling, summary="s", scope="global")
    return ordered(it)


def test_dedupe_keeps_best_verified_by_normalised_title_and_funder():
    a = item(1, "The Hult Prize 2027!", "Hult Prize Foundation", verification="listed")
    b = item(2, "Hult  Prize 2027", "Hult Prize Foundation", verification="verified")
    c = item(3, "Hult Prize 2027", "Other funder")
    out = merge.dedupe([a, b, c])
    assert sorted(i["id"] for i in out) == ["x-2", "x-3"]


def test_dedupe_tie_prefers_most_recent():
    a = item(1, "Same", updated="2026-12-01T00:00:00Z")
    b = item(2, "Same", updated="2026-12-10T00:00:00Z")
    assert [i["id"] for i in merge.dedupe([a, b])] == ["x-2"]


def test_prune_past_deadline_and_stale_rolling():
    items = [
        item(1, deadline="2026-12-12"),  # passed
        item(2, deadline="2026-12-13"),  # today: kept
        item(3, rolling=True),  # seen recently
        item(4, rolling=True),  # not seen for 91 days
        item(5),  # no deadline, seen recently
    ]
    last_seen = {"x-3": "2026-12-13", "x-4": "2026-09-13", "x-5": "2026-11-01"}
    kept = merge.prune(items, TODAY, last_seen, 90)
    assert [i["id"] for i in kept] == ["x-2", "x-3", "x-5"]


def test_finalise_drops_not_eligible_and_caps():
    items = [item(i) for i in range(10)] + [item(99, ng=False)]
    out = merge.finalise(items, TODAY, {}, {"max_items_total": 5})
    assert len(out) == 5 and all(i["id"] != "x-99" for i in out)
    # null eligibility is kept
    assert merge.finalise([item(1, ng=None)], TODAY, {}, {})[0]["id"] == "x-1"


def test_sort_deadlines_within_60_days_first_then_newest():
    items = [
        item(1, deadline="2027-06-01", posted="2026-12-12T00:00:00Z"),  # beyond 60 days
        item(2, deadline="2027-01-05"),
        item(3, deadline="2026-12-20"),
        item(4, posted="2026-12-10T00:00:00Z"),
        item(5, posted="2026-12-11T00:00:00Z"),
    ]
    out = merge.sort_items(items, TODAY, 60)
    assert [i["id"] for i in out] == ["x-3", "x-2", "x-1", "x-5", "x-4"]


def test_closing_soon_14_days():
    items = [item(1, deadline="2026-12-27"), item(2, deadline="2026-12-28"), item(3, deadline="2026-12-14"), item(4)]
    assert [i["id"] for i in merge.closing_soon(items, TODAY, 14)] == ["x-3", "x-1"]


def test_pagination_and_stale_page_cleanup(tmp_path):
    docs = str(tmp_path)
    items = [item(i) for i in range(650)]
    written = output.write_feed(docs, items, [], "2026-12-13T09:00:00Z", page_size=300)
    assert written == {"latest.json": 300, "page-2.json": 300, "page-3.json": 50, "closing-soon.json": 0}
    latest = json.load(open(os.path.join(docs, "latest.json"), encoding="utf-8"))
    assert latest["next"] == "page-2.json" and latest["count"] == 300 and latest["total"] == 650
    p3 = json.load(open(os.path.join(docs, "page-3.json"), encoding="utf-8"))
    assert p3["next"] is None and p3["count"] == 50
    assert list(latest["items"][0].keys()) == list(FIELDS)
    assert os.path.exists(os.path.join(docs, ".nojekyll"))
    # fewer items: page-3 must be deleted
    output.write_feed(docs, items[:310], [], "2026-12-13T09:00:00Z", page_size=300)
    assert not os.path.exists(os.path.join(docs, "page-3.json"))
    assert json.load(open(os.path.join(docs, "page-2.json")))["next"] is None
    # load_previous follows the chain
    assert len(output.load_previous(docs)) == 310


def test_closing_soon_file_and_utf8(tmp_path):
    docs = str(tmp_path)
    it = item(1, title="₦5m grant – Lagos", deadline="2026-12-20")
    it["amount_text"] = "Up to ₦5,000,000 / €3,000"
    output.write_feed(docs, [it], [it], "2026-12-13T09:00:00Z")
    raw = open(os.path.join(docs, "closing-soon.json"), encoding="utf-8").read()
    assert "₦5,000,000" in raw and "€3,000" in raw and "\\u20a6" not in raw
    data = json.loads(raw)
    assert data["count"] == 1 and data["next"] is None


def test_unchanged_data_gives_identical_files(tmp_path):
    docs = str(tmp_path)
    items = [item(i) for i in range(5)]
    output.write_feed(docs, items, [], "2026-12-13T09:00:00Z")
    first = open(os.path.join(docs, "latest.json"), "rb").read()
    output.write_feed(docs, items, [], "2026-12-13T15:00:00Z")  # later run, same data
    assert open(os.path.join(docs, "latest.json"), "rb").read() == first


def test_config_json_created_once_and_never_overwritten(tmp_path):
    docs = str(tmp_path)
    assert output.ensure_app_config(docs) is True
    cfg = json.load(open(os.path.join(docs, "config.json")))
    assert cfg["app_open_enabled"] is False and cfg["rewarded_enabled"] is False
    expected_keys = {
        "ads_master_switch", "native_enabled", "native_first_position", "native_interval", "banner_enabled",
        "interstitial_enabled", "interstitial_every_n_details", "interstitial_min_seconds_between",
        "interstitial_max_per_session", "app_open_enabled", "app_open_min_background_seconds", "rewarded_enabled",
        "min_app_version",
    }
    assert set(cfg) == expected_keys
    with open(os.path.join(docs, "config.json"), "w") as fh:
        json.dump({"ads_master_switch": False, "custom": 1}, fh)
    assert output.ensure_app_config(docs) is False
    assert json.load(open(os.path.join(docs, "config.json"))) == {"ads_master_switch": False, "custom": 1}


def test_dedupe_aggregator_items_with_same_official_page():
    a = item(1, "UNCCD Land Hero 2027", None, verification="listed")
    b = item(2, "The United Nations UNCCD Land Heroes Initiative 2027", "Land Heroes Initiative", verification="listed")
    c = item(3, "Another grant", None, verification="listed")
    a["official_url"] = "https://www.unccd.int/land-hero?utm=x"
    b["official_url"] = "https://unccd.int/land-hero/"
    c["official_url"] = "https://other.org/grant"
    assert sorted(i["id"] for i in merge.dedupe([a, b, c])) == ["x-2", "x-3"]
