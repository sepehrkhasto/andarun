"""Read-only public channels. Today there is one: the weather in Tehran.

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

from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.ratelimit import MINUTE, limit_per_user

from .api import api_login_required

log = logging.getLogger("andarun.channels")

CACHE_SECONDS = 600
RETRY_SECONDS = 60          # after a failure, do not hammer the service
TIMEOUT_SECONDS = 5
URL = (
    "https://api.open-meteo.com/v1/forecast?latitude=35.6892&longitude=51.3890"
    "&current=temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m"
    "&daily=weather_code,temperature_2m_max,temperature_2m_min"
    "&timezone=Asia%2FTehran&forecast_days=4"
)

_lock = threading.Lock()
_cache = {"data": None, "at": float("-inf"), "failed_at": float("-inf")}


def _fetch():
    request = urllib.request.Request(URL, headers={"User-Agent": "andarun/1"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:   # noqa: S310 (fixed https URL)
        raw = json.loads(response.read(200_000))
    current, daily = raw["current"], raw["daily"]
    return {
        "now": {
            "temp": current["temperature_2m"], "feels": current["apparent_temperature"],
            "humidity": current["relative_humidity_2m"], "wind": current["wind_speed_10m"],
            "code": current["weather_code"],
        },
        "days": [
            {"date": d, "max": hi, "min": lo, "code": c}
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
