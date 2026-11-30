"""Read-only public channels: weather and air in Tehran, coin prices, escape rooms.

The server asks Open-Meteo (no key, and on PythonAnywhere's free-plan allowlist) at most
once every CACHE_SECONDS and hands the answer to every member, so the members' browsers
never talk to a third party and the strict CSP stays as it is. If Open-Meteo cannot be
reached the last good answer is served (marked stale) rather than an error.

The clock and the Persian date need no server: the browser knows Asia/Tehran.
GET /api/channels/tehran/
"""
import json
import logging
import threading
import time
import urllib.request
from pathlib import Path

from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.ratelimit import MINUTE, limit_per_user

from .api import api_login_required

log = logging.getLogger("andarun.channels")

CACHE_SECONDS = 600
RETRY_SECONDS = 60          # after a failure, do not hammer the service
WEATHER_TIMEOUT = 6          # the forecast matters most; air quality and coins may fail faster
TIMEOUT_SECONDS = 3          # one worker serves everybody: a slow service must not hold it long
URL = (
    "https://api.open-meteo.com/v1/forecast?latitude=35.6892&longitude=51.3890"
    "&current=temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m"
    "&daily=weather_code,temperature_2m_max,temperature_2m_min"
    "&timezone=Asia%2FTehran&forecast_days=7"
)
AIR_URL = (
    "https://air-quality-api.open-meteo.com/v1/air-quality?latitude=35.6892&longitude=51.3890"
    "&current=us_aqi,pm2_5&hourly=us_aqi&timezone=Asia%2FTehran&forecast_days=7"
)

_lock = threading.Lock()
_cache = {"data": None, "at": float("-inf"), "failed_at": float("-inf")}


def _get_json(url, timeout=TIMEOUT_SECONDS):
    request = urllib.request.Request(url, headers={"User-Agent": "andarun/1"})
    with urllib.request.urlopen(request, timeout=timeout) as response:   # noqa: S310 (fixed https URLs)
        return json.loads(response.read(400_000))


def _air():
    """Air quality now and the highest US AQI of each day, or None: the weather must not depend on it."""
    try:
        raw = _get_json(AIR_URL)
        highest = {}
        for stamp, value in zip(raw["hourly"]["time"], raw["hourly"]["us_aqi"]):
            if value is not None:
                day = stamp[:10]
                highest[day] = max(highest.get(day, 0), value)
        return {"now": raw["current"]["us_aqi"], "pm25": raw["current"]["pm2_5"], "days": highest}
    except Exception as exc:
        log.warning("air quality fetch failed: %s", type(exc).__name__)
        return None


def _fetch():
    raw = _get_json(URL, WEATHER_TIMEOUT)
    current, daily = raw["current"], raw["daily"]
    air = _air()
    return {
        "air": None if air is None else {"now": air["now"], "pm25": air["pm25"]},
        "now": {
            "temp": current["temperature_2m"], "feels": current["apparent_temperature"],
            "humidity": current["relative_humidity_2m"], "wind": current["wind_speed_10m"],
            "code": current["weather_code"],
        },
        "days": [
            {"date": d, "max": hi, "min": lo, "code": c, "aqi": None if air is None else air["days"].get(d)}
            for d, hi, lo, c in zip(daily["time"], daily["temperature_2m_max"], daily["temperature_2m_min"], daily["weather_code"])
        ],
    }


def tehran_weather():
    """(data, fresh): the cached forecast, refreshed when old. data is None if there never was one."""
    now = time.monotonic()
    with _lock:
        age = now - _cache["at"]
        if _cache["data"] is not None and age < CACHE_SECONDS:
            return _cache["data"], True
        if now - _cache["failed_at"] < RETRY_SECONDS:
            return _cache["data"], False
        try:
            _cache["data"], _cache["at"] = _fetch(), now
            return _cache["data"], True
        except Exception as exc:   # network, timeout, bad JSON: keep the last answer
            _cache["failed_at"] = now
            log.warning("weather fetch failed: %s", type(exc).__name__)
            return _cache["data"], False


@never_cache
@api_login_required
@limit_per_user("channel", 60, MINUTE, methods=("GET",), local=True)
@require_http_methods(["GET"])
def tehran(request):
    data, fresh = tehran_weather()
    if data is None:
        return JsonResponse({"ok": False}, status=503)
    return JsonResponse({"ok": True, "fresh": fresh, **data})


# ---------- escape rooms: the list Sepehr and friends have played ----------

_escape = {"data": None}


@never_cache
@api_login_required
@limit_per_user("channel", 60, MINUTE, methods=("GET",), local=True)
@require_http_methods(["GET"])
def escape_rooms(request):
    """A fixed list kept in chat/data/escape_rooms.json, read once and served to members."""
    if _escape["data"] is None:
        path = Path(__file__).resolve().parent / "data" / "escape_rooms.json"
        _escape["data"] = json.loads(path.read_text(encoding="utf-8"))
    return JsonResponse(_escape["data"])


# ---------- a small cache for the other feeds ----------

class _Feed:
    """One third-party answer shared by everybody: refreshed when older than `seconds` or when
    `key()` changes, the last good answer kept (stale) while the service is down."""

    def __init__(self, seconds, fetch_name, key=None):
        self.seconds, self.fetch_name, self.key = seconds, fetch_name, key
        self.reset()

    def reset(self):
        self.data, self.at, self.failed_at, self.stamp = None, float("-inf"), float("-inf"), None
        self.lock = threading.Lock()

    def get(self):
        now = time.monotonic()
        stamp = self.key() if self.key else None
        with self.lock:
            if self.data is not None and now - self.at < self.seconds and stamp == self.stamp:
                return self.data, True
            if now - self.failed_at < RETRY_SECONDS:
                return self.data, False
            try:
                self.data, self.at, self.stamp = globals()[self.fetch_name](), now, stamp
                return self.data, True
            except Exception as exc:
                self.failed_at = now
                log.warning("%s failed: %s", self.fetch_name, type(exc).__name__)
                return self.data, False


def _serve(feed):
    data, fresh = feed.get()
    if data is None:
        return JsonResponse({"ok": False}, status=503)
    return JsonResponse({"ok": True, "fresh": fresh, **data})


# ---------- prices of coins in US dollars (CoinGecko, no key) ----------

COINS = ("bitcoin", "ethereum", "tether", "binancecoin", "solana", "ripple", "the-open-network", "dogecoin", "tron")


def _fetch_market():
    raw = _get_json(
        "https://api.coingecko.com/api/v3/simple/price?ids=" + ",".join(COINS)
        + "&vs_currencies=usd&include_24hr_change=true"
    )
    return {"coins": [
        {"id": coin, "usd": raw[coin]["usd"], "change": raw[coin].get("usd_24h_change")}
        for coin in COINS if coin in raw and raw[coin].get("usd") is not None
    ]}


_market = _Feed(120, "_fetch_market")


@never_cache
@api_login_required
@limit_per_user("channel", 60, MINUTE, methods=("GET",), local=True)
@require_http_methods(["GET"])
def market(request):
    return _serve(_market)
