"""Central Thread-Safe Rate Limiter, TTL Cache & Exponential Back-Off Gateway.

Every outbound HTTP call routes through `rate_limited_request(...)` using limits
from `data/rate_limits.json` capped strictly at <=70% (`safety_factor`) of each
provider's documented limit:
  - Per-provider sliding-window caps: per_sec, per_min, per_30m
  - Per-endpoint minimum spacing (crucial for NSE/NSEIX)
  - Optional GET TTL response cache
  - Exponential back-off (with jitter) on HTTP 403 / 429 / 5xx — never crashes on 429
  - Live usage snapshot exported via `get_limiter_metrics()` for `/api/health`
"""

from __future__ import annotations

import collections
import json
import random
import threading
import time
from pathlib import Path
from typing import Any

import requests

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "data" / "rate_limits.json"


class RateLimitExhausted(RuntimeError):
    """Raised cleanly when all retries on 429/403/5xx are exhausted (caller falls back)."""


class _ProviderState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.hits: collections.deque[float] = collections.deque()
        self.last_endpoint: dict[str, float] = {}
        self.total_ok = 0
        self.total_429 = 0
        self.total_403 = 0
        self.total_err = 0
        self.total_cache_hits = 0
        self.last_backoff_sec = 0.0
        self.last_status: int | None = None


class CentralRateLimiter:
    def __init__(self, config_path: Path = CONFIG_PATH) -> None:
        self.config_path = config_path
        self._cfg_lock = threading.Lock()
        self._cfg = self._load_cfg()
        self._providers: dict[str, _ProviderState] = {}
        self._cache: dict[str, tuple[float, Any]] = {}
        self._cache_lock = threading.Lock()

    def _load_cfg(self) -> dict[str, Any]:
        if self.config_path.exists():
            return json.loads(self.config_path.read_text(encoding="utf-8"))
        return {"safety_factor": 0.70, "providers": {}}

    def reload_config(self) -> None:
        with self._cfg_lock:
            self._cfg = self._load_cfg()

    def _p_cfg(self, provider: str) -> dict[str, Any]:
        with self._cfg_lock:
            sf = float(self._cfg.get("safety_factor", 0.70))
            base = dict((self._cfg.get("providers") or {}).get(provider, {
                "official_per_sec": 2,
                "official_per_min": 40,
                "official_per_30m": 600,
                "min_interval_sec": 0.5,
                "cache_ttl_sec": 5,
                "max_retries": 2,
                "backoff_base_sec": 1.0,
                "backoff_cap_sec": 20.0,
            }))
        base["eff_per_sec"] = max(1, int(base["official_per_sec"] * sf))
        base["eff_per_min"] = max(1, int(base["official_per_min"] * sf))
        base["eff_per_30m"] = max(1, int(base["official_per_30m"] * sf))
        return base

    def _p_state(self, provider: str) -> _ProviderState:
        st = self._providers.get(provider)
        if st is None:
            st = _ProviderState()
            self._providers[provider] = st
        return st

    def _acquire(self, provider: str, endpoint_key: str) -> None:
        pc = self._p_cfg(provider)
        st = self._p_state(provider)
        while True:
            wait = 0.0
            now = time.monotonic()
            with st.lock:
                # Prune > 1800s
                while st.hits and (now - st.hits[0]) > 1800.0:
                    st.hits.popleft()
                # Endpoint spacing
                last_ep = st.last_endpoint.get(endpoint_key, 0.0)
                ep_wait = pc["min_interval_sec"] - (now - last_ep)
                if ep_wait > wait:
                    wait = ep_wait
                # Window caps
                h_1s = sum(1 for t in st.hits if now - t < 1.0)
                h_1m = sum(1 for t in st.hits if now - t < 60.0)
                if h_1s >= pc["eff_per_sec"]:
                    wait = max(wait, 0.25)
                if h_1m >= pc["eff_per_min"]:
                    wait = max(wait, 1.0)
                if len(st.hits) >= pc["eff_per_30m"]:
                    wait = max(wait, max(0.5, 1800.0 - (now - st.hits[0])))
                if wait <= 0.0:
                    st.hits.append(now)
                    st.last_endpoint[endpoint_key] = now
                    return
            time.sleep(min(wait, 5.0))

    def request(
        self,
        provider: str,
        method: str,
        url: str,
        session: requests.Session | None = None,
        endpoint_key: str | None = None,
        cache_ttl_sec: float | None = None,
        sleep_fn=time.sleep,
        **kwargs: Any,
    ) -> requests.Response:
        pc = self._p_cfg(provider)
        st = self._p_state(provider)
        ep_key = endpoint_key or url.split("?")[0]
        ttl = pc["cache_ttl_sec"] if cache_ttl_sec is None else cache_ttl_sec
        is_get = method.upper() == "GET"
        cache_key = f"{provider}:{url}"

        if is_get and ttl > 0:
            with self._cache_lock:
                hit = self._cache.get(cache_key)
                if hit and (time.monotonic() - hit[0]) < ttl:
                    with st.lock:
                        st.total_cache_hits += 1
                    return hit[1]

        caller = session if session is not None else requests
        max_retries = int(pc["max_retries"])
        base_b = float(pc["backoff_base_sec"])
        cap_b = float(pc["backoff_cap_sec"])
        last_exc: Exception | None = None

        for attempt in range(max_retries + 1):
            self._acquire(provider, ep_key)
            try:
                resp = caller.request(method.upper(), url, **kwargs)
                with st.lock:
                    st.last_status = resp.status_code
                if resp.status_code in (429, 403, 502, 503, 504):
                    with st.lock:
                        if resp.status_code == 429:
                            st.total_429 += 1
                        elif resp.status_code == 403:
                            st.total_403 += 1
                        else:
                            st.total_err += 1
                    if attempt >= max_retries:
                        raise RateLimitExhausted(f"[{provider}] HTTP {resp.status_code} exhausted after {attempt + 1} attempts for {ep_key}")
                    ra = resp.headers.get("Retry-After")
                    delay = float(ra) if (ra and ra.isdigit()) else min(cap_b, base_b * (2 ** attempt) + random.uniform(0.05, 0.35))
                    with st.lock:
                        st.last_backoff_sec = round(delay, 2)
                    sleep_fn(delay)
                    continue
                with st.lock:
                    st.total_ok += 1
                if is_get and ttl > 0 and resp.status_code == 200:
                    with self._cache_lock:
                        self._cache[cache_key] = (time.monotonic(), resp)
                return resp
            except RateLimitExhausted:
                raise
            except Exception as e:
                last_exc = e
                with st.lock:
                    st.total_err += 1
                if attempt >= max_retries:
                    raise RateLimitExhausted(f"[{provider}] Request failed after {attempt + 1} attempts: {e}") from e
                delay = min(cap_b, base_b * (2 ** attempt))
                with st.lock:
                    st.last_backoff_sec = round(delay, 2)
                sleep_fn(delay)

        raise RateLimitExhausted(f"[{provider}] Failed: {last_exc}")

    def get(self, provider: str, url: str, **kwargs: Any) -> requests.Response:
        return self.request(provider, "GET", url, **kwargs)

    def post(self, provider: str, url: str, **kwargs: Any) -> requests.Response:
        return self.request(provider, "POST", url, **kwargs)

    def metrics(self) -> dict[str, Any]:
        now = time.monotonic()
        out: dict[str, Any] = {}
        for name in set(list((self._cfg.get("providers") or {}).keys()) + list(self._providers.keys())):
            pc = self._p_cfg(name)
            st = self._p_state(name)
            with st.lock:
                while st.hits and (now - st.hits[0]) > 1800.0:
                    st.hits.popleft()
                u_1m = sum(1 for t in st.hits if now - t < 60.0)
                u_30m = len(st.hits)
                out[name] = {
                    "used_1m": u_1m,
                    "cap_1m": pc["eff_per_min"],
                    "pct_1m": round(u_1m / max(1, pc["eff_per_min"]) * 100.0, 1),
                    "used_30m": u_30m,
                    "cap_30m": pc["eff_per_30m"],
                    "ok": st.total_ok,
                    "cache_hits": st.total_cache_hits,
                    "http_429": st.total_429,
                    "http_403": st.total_403,
                    "errors": st.total_err,
                    "last_backoff_sec": st.last_backoff_sec,
                    "last_status": st.last_status,
                }
        return out


# Global singleton limiter used across all Kautilya modules
LIMITER = CentralRateLimiter()
