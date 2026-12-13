from grantfinda_collector import trust
from grantfinda_collector.enrich import build_item
from grantfinda_collector.models import RawItem
from grantfinda_collector.trust import detect_red_flags, verification_level

from conftest import NOW, read_fixture


def scam_item():
    text = read_fixture("scam_page.txt")
    raw = RawItem(
        id="sub-scam", source="Organiser submissions", source_kind="submission",
        source_url="https://fg-grants-nigeria.blogspot.com/apply", title=text.splitlines()[0], text=text,
        official_url="https://fg-grants-nigeria.blogspot.com/apply",
    )
    return build_item(raw, None, NOW), text


def legit_item():
    text = read_fixture("legit_page.txt")
    raw = RawItem(
        id="wl-legit", source="Example Foundation", source_kind="watchlist",
        source_url="https://www.examplefoundation.org/programme", title=text.splitlines()[0], text=text,
        official_url="https://www.examplefoundation.org/programme",
        hard={"funder": "Example Foundation", "official_url": "https://www.examplefoundation.org/programme"},
    )
    return build_item(raw, None, NOW, official_domains={"examplefoundation.org"}), text


def test_fake_fg_grant_gets_all_relevant_flags():
    item, _ = scam_item()
    flags = set(item["red_flags"])
    assert trust.FLAG_FEE in flags
    assert trust.FLAG_BANK in flags
    assert trust.FLAG_CHAT_ONLY in flags
    assert trust.FLAG_GUARANTEED in flags
    assert trust.FLAG_IMPERSONATION in flags
    assert trust.FLAG_FREE_EMAIL in flags
    assert item["verification"] == "unconfirmed"  # blogspot is an open host, never an official page
    assert item["application_fee"] is True


def test_legitimate_foundation_has_no_flags():
    item, _ = legit_item()
    assert item["red_flags"] == []
    assert item["verification"] == "verified"
    assert item["application_fee"] is False
    assert item["deadline"] == "2027-03-01"
    assert item["amount_max"] == 5000 and item["currency"] == "USD"


def test_whatsapp_with_official_site_is_not_chat_only():
    item = {"title": "Grant", "official_url": "https://www.examplefoundation.org/x"}
    assert trust.FLAG_CHAT_ONLY not in detect_red_flags(item, "Questions? WhatsApp us on +234...")


def test_unrealistic_amount_without_funder():
    item = {"title": "Mega grant", "amount_max": 2_000_000_000, "currency": "NGN", "funder": None, "verification": "unconfirmed"}
    assert trust.FLAG_UNREALISTIC in detect_red_flags(item, "")
    item = {"title": "Big research grant", "amount_max": 5_000_000, "currency": "USD", "funder": "Wellcome", "verification": "verified",
            "official_url": "https://wellcome.org/x"}
    assert trust.FLAG_UNREALISTIC not in detect_red_flags(item, "")


def test_government_names_on_official_domain_are_fine():
    item = {"title": "CBN intervention fund for SMEs", "official_url": "https://www.cbn.gov.ng/devfin/"}
    assert trust.FLAG_IMPERSONATION not in detect_red_flags(item, "Central Bank of Nigeria scheme")
    item = {"title": "CBN intervention fund for SMEs", "official_url": "https://cbn-grant-portal.com.ng/"}
    assert trust.FLAG_IMPERSONATION in detect_red_flags(item, "")


def test_verification_levels():
    assert verification_level("api", "https://www.grants.gov/search-results-detail/1") == "verified"
    assert verification_level("watchlist", "https://www.boi.ng/") == "verified"
    assert verification_level("aggregator", "https://www.greenfieldfoundation.org/grant") == "listed"
    assert verification_level("aggregator", None) == "unconfirmed"
    assert verification_level("aggregator", "https://forms.gle/abc") == "unconfirmed"
    assert verification_level("submission", "https://smedan.gov.ng/programme") == "verified"
    assert verification_level("submission", "https://www.hultprize.org/", {"hultprize.org"}) == "verified"
    assert verification_level("submission", "https://random-org.com/") == "listed"
    assert verification_level("submission", None) == "unconfirmed"
