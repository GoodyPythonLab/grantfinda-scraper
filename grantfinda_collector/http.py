"""Polite HTTP: robots.txt, per-host delay, crawl-delay, timeouts, limited retries."""

from __future__ import annotations

import logging
import random
import time
import urllib.robotparser
from typing import Callable, Optional
from urllib.parse import urlparse

import requests

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}


class FetchError(Exception):
    pass


class RobotsDisallowed(FetchError):
    pass


class PoliteFetcher:
    def __init__(
        self,
        user_agent: str,
        delay_min: float = 1.5,
        delay_max: float = 2.0,
        timeout: float = 20,
        max_retries: int = 2,
        max_crawl_delay: float = 10,
        session: Optional[requests.Session] = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.user_agent = user_agent
        self.delay_min = delay_min
        self.delay_max = max(delay_max, delay_min)
        self.timeout = timeout
        self.max_retries = max_retries
        self.max_crawl_delay = max_crawl_delay
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": user_agent, "Accept-Language": "en"})
        self.sleep = sleep
        self.clock = clock
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, Optional[urllib.robotparser.RobotFileParser]] = {}
        self._robots_block_all: dict[str, bool] = {}
        self.requests_made = 0

    # ---- robots.txt -------------------------------------------------------
    def _robots_for(self, url: str):
        p = urlparse(url)
        base = f"{p.scheme}://{p.netloc}"
        if base in self._robots or base in self._robots_block_all:
            return base
        robots_url = base + "/robots.txt"
        try:
            resp = self._send("GET", robots_url, check_robots=False, retries=1)
            status = resp.status_code
            if status == 200:
                rp = urllib.robotparser.RobotFileParser()
                rp.parse(resp.text.splitlines())
                self._robots[base] = rp
            elif status in (401, 403):
                log.info("robots.txt at %s returned %s: treating site as disallowed", base, status)
                self._robots_block_all[base] = True
            elif 400 <= status < 500:
                self._robots[base] = None  # no robots.txt: everything allowed
            else:
                log.warning("robots.txt at %s returned %s: skipping site this run", base, status)
                self._robots_block_all[base] = True
        except FetchError as exc:
            log.warning("robots.txt at %s unreachable (%s): skipping site this run", base, exc)
            self._robots_block_all[base] = True
        return base

    def allowed(self, url: str) -> bool:
        base = self._robots_for(url)
        if self._robots_block_all.get(base):
            return False
        rp = self._robots.get(base)
        return True if rp is None else rp.can_fetch(self.user_agent, url)

    def _crawl_delay(self, url: str) -> float:
        p = urlparse(url)
        rp = self._robots.get(f"{p.scheme}://{p.netloc}")
        if rp is None:
            return 0.0
        try:
            cd = rp.crawl_delay(self.user_agent)
        except Exception:  # pragma: no cover - malformed robots
            cd = None
        return min(float(cd), self.max_crawl_delay) if cd else 0.0

    # ---- requests ---------------------------------------------------------
    def _wait_for_host(self, url: str) -> None:
        host = urlparse(url).netloc
        last = self._last_request.get(host)
        delay = max(random.uniform(self.delay_min, self.delay_max), self._crawl_delay(url))
        if last is not None:
            remaining = delay - (self.clock() - last)
            if remaining > 0:
                self.sleep(remaining)
        self._last_request[host] = self.clock()

    def _send(self, method: str, url: str, check_robots: bool = True, retries: Optional[int] = None, **kwargs):
        if check_robots and not self.allowed(url):
            raise RobotsDisallowed(f"robots.txt disallows {url}")
        retries = self.max_retries if retries is None else retries
        kwargs.setdefault("timeout", self.timeout)
        last_exc: Optional[Exception] = None
        for attempt in range(retries + 1):
            self._wait_for_host(url)
            try:
                self.requests_made += 1
                resp = self.session.request(method, url, **kwargs)
            except requests.RequestException as exc:
                last_exc = exc
                log.debug("%s %s failed (attempt %d): %s", method, url, attempt + 1, exc)
            else:
                if resp.status_code in RETRY_STATUS and attempt < retries:
                    wait = _retry_after(resp) or 2.0 * (attempt + 1)
                    self.sleep(min(wait, 30))
                    continue
                return resp
            if attempt < retries:
                self.sleep(2.0 * (attempt + 1))
        raise FetchError(f"{method} {url}: {type(last_exc).__name__}: {last_exc}")

    def get(self, url: str, **kwargs) -> requests.Response:
        resp = self._send("GET", url, **kwargs)
        if resp.status_code >= 400:
            raise FetchError(f"GET {url}: HTTP {resp.status_code}")
        return resp

    def post(self, url: str, **kwargs) -> requests.Response:
        resp = self._send("POST", url, **kwargs)
        if resp.status_code >= 400:
            raise FetchError(f"POST {url}: HTTP {resp.status_code}")
        return resp


def _retry_after(resp) -> Optional[float]:
    value = resp.headers.get("Retry-After")
    try:
        return float(value) if value else None
    except ValueError:
        return None
