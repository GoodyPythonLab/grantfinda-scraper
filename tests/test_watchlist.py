import pytest

from grantfinda_collector.http import FetchError
from grantfinda_collector.sources import watchlist
from grantfinda_collector.textutil import content_hash, extract_main_text

from conftest import FakeResponse, read_fixture

URL = "https://www.examplefoundation.org/programme"
SOURCE = {
    "name": "Example Foundation",
    "type": "watchlist",
    "url": URL,
    "funder": "Example Foundation",
    "opportunity_type": "accelerator",
    "scope": "africa",
}


def test_main_text_drops_navigation_and_cookie_banner():
    title, text = extract_main_text(read_fixture("watch_page_v1.html"))
    assert title == "Example Foundation Entrepreneurship Programme 2027"
    assert "Applications are now open" in text
    assert "We use cookies" not in text
    assert "About" not in text.splitlines()


def test_hash_ignores_volatile_lines_but_detects_real_changes():
    h1 = content_hash(extract_main_text(read_fixture("watch_page_v1.html"))[1])
    h_noise = content_hash(extract_main_text(read_fixture("watch_page_v1_noise.html"))[1])
    h2 = content_hash(extract_main_text(read_fixture("watch_page_v2.html"))[1])
    assert h1 == h_noise
    assert h1 != h2


def test_collect_builds_raw_item(ctx_factory):
    ctx, _ = ctx_factory({URL: FakeResponse(read_fixture("watch_page_v1.html"))})
    [raw] = watchlist.collect(SOURCE, ctx)
    assert raw.id == watchlist.page_id(URL)
    assert raw.source_kind == "watchlist"
    assert raw.hard == {"funder": "Example Foundation", "official_url": URL}
    assert raw.soft["opportunity_type"] == "accelerator"
    assert raw.content_hash == content_hash(raw.text)


def test_page_cap_and_empty_pages_raise(ctx_factory):
    ctx, _ = ctx_factory({URL: FakeResponse(read_fixture("watch_page_v1.html"))}, pages=0)
    with pytest.raises(FetchError):
        watchlist.collect(SOURCE, ctx)
    ctx, _ = ctx_factory({URL: FakeResponse("<html><body><div id='app'></div></body></html>")})
    with pytest.raises(FetchError):
        watchlist.collect(SOURCE, ctx)


def test_content_wrapper_with_sidebar_class_is_kept():
    body = "<p>" + ("Grant details. Application deadline: 15 January 2027. " * 40) + "</p>"
    html = f"<html><body><div class='site-content has-sidebar'><div class='sidebar-widget'>Popular posts</div>{body}</div></body></html>"
    _, text = extract_main_text(html)
    assert "15 January 2027" in text and "Popular posts" not in text


def test_html_entities_in_plain_text_are_decoded():
    from grantfinda_collector.textutil import html_to_text

    assert html_to_text("FY 2027 &ndash; 2029 BAA &amp; more") == "FY 2027 – 2029 BAA & more"
