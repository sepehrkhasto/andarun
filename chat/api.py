"""JSON endpoints used by the room page (polling, no WebSocket).

GET  /api/messages/?after=<id>   new messages, oldest first
GET  /api/messages/?tail=N       the latest N messages (when the room opens)
GET  /api/messages/?before=<id>  the page of messages just before <id>
POST /api/messages/              {"key_id", "iv", "ciphertext"}
GET  /api/room-key/              public parameters for PBKDF2
POST /api/room-key/              staff only: set a new room password
GET  /api/settings/              room options
POST /api/settings/              staff only: {"retention_days": 1|7|30|90|null}
"""
import json
import logging
from functools import wraps

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.ratelimit import HOUR, MINUTE, limit_per_user

from . import b64
from .models import (
    Message, RoomKey, RoomSettings, invalidate_room_state, live_messages,
    purge_expired_messages, room_state,
)

log = logging.getLogger("andarun.security")

PAGE_SIZE = 100
IV_BYTES = 12           # the size AES-GCM is designed for
SALT_BYTES = 16
GCM_TAG_BYTES = 16      # AES-GCM adds a 16-byte tag to every ciphertext
PAD_BLOCK = 256         # the browser pads plaintext to a multiple of this


def error(message, status):
    return JsonResponse({"error": message}, status=status)


def api_login_required(view):
    # login_required would redirect to the login page; an API should say 401
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return error("login required", 401)
        return view(request, *args, **kwargs)
    return wrapper


def read_json(request):
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError, RequestDataTooBig):
        # anything unexpected in the body is simply a bad request
        return None
    return data if isinstance(data, dict) else None


def message_json(row):
    return {
        "id": row["id"],
        "sender": row["sender__username"],
        "iv": row["iv"],
        "ciphertext": row["ciphertext"],
        "created_at": row["created_at"].isoformat(),
    }


@never_cache
@api_login_required
@limit_per_user("poll", 120, MINUTE, methods=("GET",), local=True)
@limit_per_user("send", 30, MINUTE)
@require_http_methods(["GET", "POST"])
def messages(request):
    if request.method == "POST":
        return post_message(request)

    try:
        after = int(request.GET.get("after", "0"))
        before = int(request.GET["before"]) if "before" in request.GET else None
        tail = int(request.GET["tail"]) if "tail" in request.GET else None
    except ValueError:
        return error("after, before and tail must be numbers", 400)
    if after < 0 or (before is not None and before < 1) or (tail is not None and not 1 <= tail <= PAGE_SIZE):
        return error("after, before and tail must be numbers", 400)

    # one cheap read for the key id and retention (cached for a moment) and
    # one query for the messages, as plain dicts instead of model objects
    key_id, days = room_state()
    fields = ("id", "sender__username", "iv", "ciphertext", "created_at")
    live = live_messages(days)

    if before is not None or tail is not None:
        # History, newest first: the latest `tail` messages when the room opens,
        # then older pages with ?before=<oldest id I have>. One extra row tells
        # whether anything older exists.
        size = tail or PAGE_SIZE
        older = live.filter(id__lt=before) if before is not None else live
        rows = list(older.order_by("-id").values(*fields)[:size + 1])
        has_older = len(rows) > size
        page = rows[:size][::-1]
        return JsonResponse({
            "key_id": key_id,
            "messages": [message_json(m) for m in page],
            "has_older": has_older,
            "has_more": False,
        })

    batch = list(live.filter(id__gt=after).order_by("id").values(*fields)[:PAGE_SIZE + 1])
    return JsonResponse({
        # the browser compares this with the key it holds; if the room
        # password was changed, it asks for the new one
        "key_id": key_id,
        "messages": [message_json(m) for m in batch[:PAGE_SIZE]],
        "has_more": len(batch) > PAGE_SIZE,
    })


def post_message(request):
    data = read_json(request)
    if data is None:
        return error("invalid JSON", 400)

    key = RoomKey.current()
    if key is None:
        return error("the room password is not set yet", 409)
    if data.get("key_id") != key.id:
        # encrypted with an old password: refuse, so nobody gets a message
        # they cannot read
        return error("the room password has changed", 409)

    try:
        b64.decode(data.get("iv"), exact=IV_BYTES)
        raw = b64.decode(
            data.get("ciphertext"),
            min_len=PAD_BLOCK + GCM_TAG_BYTES,
            max_len=settings.MESSAGE_MAX_BYTES + GCM_TAG_BYTES,
        )
    except ValueError as exc:
        return error(str(exc), 400)

    if (len(raw) - GCM_TAG_BYTES) % PAD_BLOCK != 0:
        # unpadded messages would leak their length; the server refuses them
        return error("ciphertext is not padded", 400)

    try:
        with transaction.atomic():
            message = Message.objects.create(
                sender=request.user, iv=data["iv"], ciphertext=data["ciphertext"],
            )
    except IntegrityError:
        # The IV is unique. Same sender and same bytes means the browser is
        # retrying a send whose answer got lost: say "stored" again instead of
        # creating a duplicate. Anything else is a reused IV, which is refused.
        earlier = Message.objects.filter(iv=data["iv"]).first()
        if earlier and earlier.sender_id == request.user.id and earlier.ciphertext == data["ciphertext"]:
            return JsonResponse(
                {"id": earlier.id, "created_at": earlier.created_at.isoformat()}, status=200,
            )
        return error("this IV was already used", 400)
    purge_expired_messages(force=False)
    return JsonResponse(
        {"id": message.id, "created_at": message.created_at.isoformat()},
        status=201,
    )


def key_json(key):
    return {
        "key_id": key.id,
        "salt": key.salt,
        "iterations": key.iterations,
        "check_iv": key.check_iv,
        "check_ciphertext": key.check_ciphertext,
    }


@never_cache
@api_login_required
@limit_per_user("room-key", 5, HOUR)
@require_http_methods(["GET", "POST"])
def room_key(request):
    if request.method == "GET":
        key = RoomKey.current()
        # no password yet is a normal state, not an error
        return JsonResponse(key_json(key) if key else {"key_id": None})

    if not request.user.is_staff:
        return error("only the room owner can change the password", 403)

    data = read_json(request)
    if data is None:
        return error("invalid JSON", 400)

    iterations = data.get("iterations")
    if (
        not isinstance(iterations, int)
        or isinstance(iterations, bool)
        or not settings.PBKDF2_MIN_ITERATIONS <= iterations <= 10_000_000
    ):
        return error("iterations out of range", 400)

    try:
        b64.decode(data.get("salt"), exact=SALT_BYTES)
        b64.decode(data.get("check_iv"), exact=IV_BYTES)
        b64.decode(data.get("check_ciphertext"), min_len=GCM_TAG_BYTES + 1, max_len=80)
    except ValueError as exc:
        return error(str(exc), 400)

    with transaction.atomic():
        # Old messages are encrypted with the old password. Nobody can read
        # them with the new one, and keeping them would only help someone
        # who learns the old password, so a new password starts a clean room.
        Message.objects.all().delete()
        RoomKey.objects.all().delete()
        key = RoomKey.objects.create(
            salt=data["salt"],
            iterations=iterations,
            check_iv=data["check_iv"],
            check_ciphertext=data["check_ciphertext"],
        )
    invalidate_room_state()
    log.warning("room password changed by %r; all messages deleted", request.user.username)
    return JsonResponse(key_json(key), status=201)


@never_cache
@api_login_required
@limit_per_user("settings", 20, HOUR)
@require_http_methods(["GET", "POST"])
def room_settings(request):
    room = RoomSettings.load()

    if request.method == "POST":
        if not request.user.is_staff:
            return error("only the room owner can change the settings", 403)
        data = read_json(request)
        if data is None or "retention_days" not in data:
            return error("invalid JSON", 400)

        days = data["retention_days"]
        if isinstance(days, bool) or days not in RoomSettings.RETENTION_CHOICES:
            return error("retention_days must be one of 1, 7, 30, 90 or null", 400)
        room.retention_days = days
        room.save(update_fields=["retention_days"])
        invalidate_room_state()
        log.info("retention set to %r days by %r", days, request.user.username)
        # a shorter period applies at once, not at the next message
        purge_expired_messages()

    return JsonResponse({
        "retention_days": room.retention_days,
        "choices": list(RoomSettings.RETENTION_CHOICES),
        "can_edit": request.user.is_staff,
    })
