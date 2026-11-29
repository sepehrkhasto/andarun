"""Fixed-window rate limits stored in the database.

On PythonAnywhere the web workers share nothing but the SQLite file, so the
counters live in a table instead of in memory. Identifiers (IP address,
username, user id) are stored only as an HMAC with SECRET_KEY, so the table
does not keep anyone's IP address in clear text.
"""
import hashlib
import hmac
import logging
import threading
import time
from datetime import timedelta
from functools import wraps

from django.conf import settings
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone

from .models import RateLimit

log = logging.getLogger("andarun.security")

MINUTE = 60
HOUR = 60 * MINUTE


def client_ip(request):
    # Behind PythonAnywhere's load balancer REMOTE_ADDR is the balancer
    # itself; the real address is in X-Real-IP. Only trust a header that
    # your host sets, never one a client could send.
    header = settings.CLIENT_IP_HEADER
    value = request.META.get(header, "") if header else ""
    return (value or request.META.get("REMOTE_ADDR", "")).split(",")[0].strip()


def _digest(scope, identifier):
    message = f"{scope}\n{identifier}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()


def hit(scope, identifier, limit, window):
    """Count one attempt. Returns 0 if it is allowed, else seconds to wait."""
    now = timezone.now()
    with transaction.atomic():
        # select_for_update is ignored by SQLite (there an IMMEDIATE
        # transaction already serialises writers) but keeps this correct
        # on PostgreSQL too
        counter, created = RateLimit.objects.select_for_update().get_or_create(
            key=_digest(scope, identifier),
            defaults={"window_start": now, "count": 0},
        )
        if created:
            # cheap housekeeping: no window is longer than a day
            RateLimit.objects.filter(window_start__lt=now - timedelta(days=1)).delete()
        elif (now - counter.window_start).total_seconds() >= window:
            counter.window_start = now
            counter.count = 0
        counter.count += 1
        counter.save(update_fields=["window_start", "count"])

    if counter.count <= limit:
        return 0
    if counter.count == limit + 1:
        log.warning("rate limit reached: %s", scope)
    elapsed = (now - counter.window_start).total_seconds()
    return max(1, int(window - elapsed) + 1)


_local_lock = threading.Lock()
_local_counters = {}    # (scope, identifier) -> [window_start, count]


def hit_local(scope, identifier, limit, window):
    """Like hit(), but the counter lives in this process's memory.

    Polling happens every few seconds from every member, so counting it in
    the database would mean a disk write per poll. A memory counter costs
    nothing. With several workers the real limit is "limit x workers",
    which is fine for a flood guard (the database limiter stays on login,
    signup, sending and every other action where exactness matters).
    """
    now = time.monotonic()
    with _local_lock:
        if len(_local_counters) > 2000:
            for key in [k for k, v in _local_counters.items() if now - v[0] >= window]:
                del _local_counters[key]
        entry = _local_counters.get((scope, identifier))
        if entry is None or now - entry[0] >= window:
            entry = _local_counters[(scope, identifier)] = [now, 0]
        entry[1] += 1
        count, started = entry[1], entry[0]
    if count <= limit:
        return 0
    if count == limit + 1:
        log.warning("rate limit reached: %s", scope)
    return max(1, int(window - (now - started)) + 1)


def reset(scope, identifier):
    RateLimit.objects.filter(key=_digest(scope, identifier)).delete()


def too_many(request, wait, *, json=False):
    if json:
        response = JsonResponse({"error": "too many requests, try again later"}, status=429)
    else:
        minutes = max(1, round(wait / MINUTE))
        response = render(request, "429.html", {"minutes": minutes}, status=429)
    response["Retry-After"] = str(wait)
    return response


def limit_per_user(scope, limit, window, methods=("POST",), local=False):
    """Decorator for JSON views. Must sit below the login check."""
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if request.method in methods and request.user.is_authenticated:
                counter = hit_local if local else hit
                wait = counter(scope, request.user.pk, limit, window)
                if wait:
                    return too_many(request, wait, json=True)
            return view(request, *args, **kwargs)
        return wrapper
    return decorator
