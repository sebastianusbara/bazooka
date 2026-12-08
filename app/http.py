from __future__ import annotations

import logging
import threading
import time
from typing import Any, Optional
from urllib.parse import urlparse

import httpx

log = logging.getLogger("bazooka.http")

# Satu client dipakai ulang supaya koneksi TLS/HTTP bisa keep-alive.
# httpx.Client aman dipakai dari beberapa thread; request tetap punya timeout sendiri.
_client: Optional[httpx.Client] = None

# Status yang layak dicoba ulang: rate-limit + gangguan sementara di sisi server.
_RETRY_STATUS = {429, 500, 502, 503, 504}
_MAX_ATTEMPTS = 4

# Jupiter lite-api punya kuota per-IP yang ketat. Jarak minimum per host menjaga
# laju tetap rendah; kalau tetap kena 429, kita tunggu sampai header reset.
# GeckoTerminal publik ~30 request/menit → beri jarak aman.
_THROTTLE_SECONDS = {
    "lite-api.jup.ag": 0.5,
    "api.jup.ag": 0.5,
    "api.geckoterminal.com": 2.5,
}
_throttle_lock = threading.Lock()
_next_allowed: dict[str, float] = {}


def _get_client() -> httpx.Client:
    global _client
    if _client is None:
        _client = httpx.Client(
            timeout=httpx.Timeout(30.0, connect=10.0),
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
            follow_redirects=False,
        )
    return _client


def _throttle(url: str) -> None:
    host = urlparse(url).hostname or ""
    spacing = _THROTTLE_SECONDS.get(host, 0.0)
    if spacing <= 0:
        return
    with _throttle_lock:
        now = time.monotonic()
        earliest = _next_allowed.get(host, 0.0)
        wait = max(0.0, earliest - now)
        _next_allowed[host] = max(now, earliest) + spacing
    if wait > 0:
        time.sleep(wait)


def _quota_delay(url: str, resp: httpx.Response, attempt: int) -> float:
    """Hitung jeda untuk 429 berdasarkan header reset, lalu catat cooldown host."""
    host = urlparse(url).hostname or ""
    delay = 1.0 + attempt
    reset = resp.headers.get("x-ratelimit-reset")
    if reset:
        try:
            delay = max(delay, float(reset) - time.time() + 0.3)
        except ValueError:
            pass
    ra = resp.headers.get("retry-after")
    if ra:
        try:
            delay = max(delay, float(ra))
        except ValueError:
            pass
    delay = min(max(delay, 0.5), 15.0)
    with _throttle_lock:
        _next_allowed[host] = max(_next_allowed.get(host, 0.0), time.monotonic() + delay)
    return delay


def _retry_delay(resp: Optional[httpx.Response], attempt: int) -> float:
    """Backoff untuk error non-rate-limit."""
    if resp is not None:
        ra = resp.headers.get("retry-after")
        if ra:
            try:
                return min(float(ra), 5.0)
            except ValueError:
                pass
    return min(1.0 * (2**attempt), 4.0)


def _request(method: str, url: str, **kwargs: Any) -> Any:
    """HTTP request + throttle per host + retry terbatas untuk 429/5xx."""
    last_exc: Optional[Exception] = None
    last_resp: Optional[httpx.Response] = None
    for attempt in range(_MAX_ATTEMPTS):
        _throttle(url)
        try:
            last_resp = _get_client().request(method, url, **kwargs)
        except (httpx.TimeoutException, httpx.TransportError) as e:
            last_exc = e
            if attempt == _MAX_ATTEMPTS - 1:
                raise
            time.sleep(_retry_delay(None, attempt))
            continue

        if last_resp.status_code in _RETRY_STATUS and attempt < _MAX_ATTEMPTS - 1:
            if last_resp.status_code == 429:
                delay = _quota_delay(url, last_resp, attempt)
            else:
                delay = _retry_delay(last_resp, attempt)
            log.debug("http %s %s -> retry dalam %.1fs", last_resp.status_code, url, delay)
            time.sleep(delay)
            continue

        last_resp.raise_for_status()
        return last_resp.json()

    if last_exc is not None:
        raise last_exc
    assert last_resp is not None
    last_resp.raise_for_status()
    return last_resp.json()


def get_json(
    url: str,
    params: Optional[dict] = None,
    headers: Optional[dict] = None,
    timeout: float = 15.0,
) -> Any:
    h = {"accept": "application/json"}
    if headers:
        h.update(headers)
    return _request(
        "GET", url, params=params, headers=h, timeout=timeout, follow_redirects=True
    )


def post_json(
    url: str,
    json: Any,
    headers: Optional[dict] = None,
    timeout: float = 30.0,
) -> Any:
    h = {"content-type": "application/json", "accept": "application/json"}
    if headers:
        h.update(headers)
    return _request("POST", url, json=json, headers=h, timeout=timeout)
