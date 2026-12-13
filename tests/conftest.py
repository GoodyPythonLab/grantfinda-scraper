import json
import os
import sys
from datetime import date

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from grantfinda_collector.sources.base import PageBudget, SourceContext  # noqa: E402

FIXTURES = os.path.join(ROOT, "tests", "fixtures")
TODAY = date(2026, 12, 13)
NOW = "2026-12-13T09:00:00Z"


def fixture_path(name):
    return os.path.join(FIXTURES, name)


def read_fixture(name, mode="r"):
    with open(fixture_path(name), mode, **({} if "b" in mode else {"encoding": "utf-8"})) as fh:
        return fh.read()


def load_json(name):
    return json.loads(read_fixture(name))


class FakeResponse:
    def __init__(self, body=b"", status=200, headers=None, json_data=None):
        if json_data is not None:
            body = json.dumps(json_data)
        self.content = body.encode("utf-8") if isinstance(body, str) else body
        self.text = self.content.decode("utf-8", "replace")
        self.status_code = status
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}
        self._json = json_data

    def json(self):
        return self._json if self._json is not None else json.loads(self.text)


class FakeFetcher:
    """Stands in for PoliteFetcher: routes are url -> FakeResponse, or callables(method, url, kwargs)."""

    def __init__(self, routes=None, user_agent="GrantFindaBot/1.0 (+test)"):
        self.routes = dict(routes or {})
        self.calls = []
        self.requests_made = 0
        self.user_agent = user_agent

    def _resolve(self, method, url, kwargs):
        self.calls.append((method, url, kwargs))
        self.requests_made += 1
        route = self.routes.get(url)
        if route is None:
            from grantfinda_collector.http import FetchError

            raise FetchError(f"no fake route for {url}")
        resp = route(method, url, kwargs) if callable(route) else route
        if isinstance(resp, Exception):
            raise resp
        if resp.status_code >= 400:
            from grantfinda_collector.http import FetchError

            raise FetchError(f"{method} {url}: HTTP {resp.status_code}")
        return resp

    def get(self, url, **kwargs):
        return self._resolve("GET", url, kwargs)

    def post(self, url, **kwargs):
        return self._resolve("POST", url, kwargs)


@pytest.fixture
def ctx_factory():
    def make(routes=None, is_known=None, pages=100, base_dir=None):
        fetcher = FakeFetcher(routes)
        ctx = SourceContext(
            fetcher=fetcher,
            today=TODAY,
            budget=PageBudget(pages),
            is_known=is_known or (lambda _i, _h: False),
            official_domains=set(),
            base_dir=base_dir,
        )
        return ctx, fetcher

    return make


def base_config(sources):
    from grantfinda_collector.config import DEFAULTS, check_sources

    cfg = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULTS.items()}
    cfg["sources"] = sources
    check_sources(cfg["sources"])
    return cfg
