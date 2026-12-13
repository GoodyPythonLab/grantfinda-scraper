import pytest
import requests
import responses

from grantfinda_collector.http import FetchError, PoliteFetcher, RobotsDisallowed

UA = "GrantFindaBot/1.0 (+https://github.com/example/grantfinda-scraper)"


def fetcher(**kw):
    sleeps = []
    t = [100.0]

    def sleep(s):
        sleeps.append(s)
        t[0] += s

    f = PoliteFetcher(UA, sleep=sleep, clock=lambda: t[0], **kw)
    return f, sleeps


@responses.activate
def test_robots_disallow_is_respected():
    responses.get("https://site.test/robots.txt", body="User-agent: *\nDisallow: /private/\n")
    responses.get("https://site.test/public", body="ok")
    f, _ = fetcher()
    assert f.get("https://site.test/public").text == "ok"
    with pytest.raises(RobotsDisallowed):
        f.get("https://site.test/private/page")
    assert all(c.request.headers["User-Agent"] == UA for c in responses.calls)


@responses.activate
def test_missing_robots_allows_and_403_robots_blocks():
    responses.get("https://a.test/robots.txt", status=404)
    responses.get("https://a.test/x", body="ok")
    responses.get("https://b.test/robots.txt", status=403)
    f, _ = fetcher()
    assert f.allowed("https://a.test/x")
    assert not f.allowed("https://b.test/x")


@responses.activate
def test_delay_between_requests_to_same_host_and_crawl_delay():
    responses.get("https://c.test/robots.txt", body="User-agent: *\nCrawl-delay: 5\n")
    responses.get("https://c.test/1", body="1")
    responses.get("https://c.test/2", body="2")
    f, sleeps = fetcher()
    f.get("https://c.test/1")
    f.get("https://c.test/2")
    assert sleeps and all(s >= 1.5 for s in sleeps)
    assert any(s >= 5 for s in sleeps)  # crawl-delay honoured


@responses.activate
def test_retries_twice_then_fails():
    responses.get("https://d.test/robots.txt", status=404)
    responses.get("https://d.test/x", body=requests.ConnectionError("boom"))
    f, _ = fetcher(max_retries=2)
    with pytest.raises(FetchError):
        f.get("https://d.test/x")
    page_calls = [c for c in responses.calls if c.request.url == "https://d.test/x"]
    assert len(page_calls) == 3  # first try + 2 retries


@responses.activate
def test_retry_on_503_then_success():
    responses.get("https://e.test/robots.txt", status=404)
    responses.get("https://e.test/x", status=503)
    responses.get("https://e.test/x", body="ok")
    f, _ = fetcher()
    assert f.get("https://e.test/x").text == "ok"


@responses.activate
def test_unreachable_robots_skips_site():
    responses.get("https://f.test/robots.txt", body=requests.ConnectionError("down"))
    f, _ = fetcher()
    assert not f.allowed("https://f.test/page")
