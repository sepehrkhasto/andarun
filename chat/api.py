"""JSON endpoints used by the room page (polling, no WebSocket).

GET  /api/rooms/                         the rooms of this member, with the latest message id of each
GET  /api/rooms/<id>/messages/?after=<id>   new messages, oldest first
GET  /api/rooms/<id>/messages/?tail=N       the latest N messages (when the room opens)
GET  /api/rooms/<id>/messages/?before=<id>  the page of messages just before <id>
POST /api/rooms/<id>/messages/           {"key_id", "iv", "ciphertext", "purge"?}
GET  /api/rooms/<id>/key/                public parameters for PBKDF2
POST /api/rooms/<id>/key/                staff only: set a new room password
GET  /api/rooms/<id>/settings/           name, retention, members
POST /api/rooms/<id>/settings/           staff only: {"retention_days"?, "name"?}
GET  /api/rooms/<id>/photo/              the encrypted room photo
POST /api/rooms/<id>/photo/              staff only: {"key_id", "iv", "ciphertext"} or {"clear": true}
POST /api/me/                            {"color": "#rrggbb" or ""}

A room the person is not a member of looks like a room that does not exist.
"""
import json
import logging
from functools import wraps

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
import re

from django.db import IntegrityError, transaction
from django.db.models import Exists, Max, OuterRef
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.ratelimit import HOUR, MINUTE, limit_per_user

from . import b64
from .models import (
    Message, Room, RoomKey, invalidate_room_state, live_messages,
    purge_expired_messages, room_key_id,
)

log = logging.getLogger("andarun.security")

PAGE_SIZE = 100
IV_BYTES = 12           # the size AES-GCM is designed for
SALT_BYTES = 16
GCM_TAG_BYTES = 16      # AES-GCM adds a 16-byte tag to every ciphertext
PAD_BLOCK = 256         # the browser pads plaintext to a multiple of this
PHOTO_MAX_BYTES = 60_000   # an encrypted room photo (the browser shrinks it first)
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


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


def room_view(view):
    """Look the room up for this member, or answer 404. Sits below the login check."""
    @wraps(view)
    def wrapper(request, room_id, *args, **kwargs):
        # the encrypted photo (up to 60 KB) is only read by the photo endpoint, not on every poll
        room = Room.objects.filter(id=room_id, members=request.user).defer("photo_ciphertext").first()
        if room is None:
            return error("no such room", 404)
        return view(request, room, *args, **kwargs)
    return wrapper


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
@limit_per_user("send", 60, MINUTE)
@require_http_methods(["GET", "POST"])
@room_view
def messages(request, room):
    if request.method == "POST":
        return post_message(request, room)

    try:
        after = int(request.GET.get("after", "0"))
        before = int(request.GET["before"]) if "before" in request.GET else None
        tail = int(request.GET["tail"]) if "tail" in request.GET else None
    except ValueError:
        return error("after, before and tail must be numbers", 400)
    if after < 0 or (before is not None and before < 1) or (tail is not None and not 1 <= tail <= PAGE_SIZE):
        return error("after, before and tail must be numbers", 400)

    # one cheap read for the key id (cached for a moment) and one query for
    # the messages, as plain dicts instead of model objects
    key_id = room_key_id(room.id)
    fields = ("id", "sender__username", "iv", "ciphertext", "created_at")
    live = live_messages(room)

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


def post_message(request, room):
    data = read_json(request)
    if data is None:
        return error("invalid JSON", 400)

    key = RoomKey.current(room)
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

    # "purge": the id of one of the sender's own messages to erase for good, in
    # the same step that stores the encrypted "deleted" notice. Only the
    # sender's rows in this room can match, so nobody can erase someone else's.
    purge = data.get("purge")
    if purge is not None and (isinstance(purge, bool) or not isinstance(purge, int)):
        return error("purge must be a message id", 400)

    try:
        with transaction.atomic():
            message = Message.objects.create(
                room=room, sender=request.user, iv=data["iv"], ciphertext=data["ciphertext"],
            )
            if purge is not None:
                Message.objects.filter(id=purge, room=room, sender=request.user).delete()
    except IntegrityError:
        # The IV is unique. Same sender and same bytes means the browser is
        # retrying a send whose answer got lost: say "stored" again instead of
        # creating a duplicate. Anything else is a reused IV, which is refused.
        earlier = Message.objects.filter(iv=data["iv"]).first()
        if earlier and earlier.room_id == room.id and earlier.sender_id == request.user.id \
                and earlier.ciphertext == data["ciphertext"]:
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
@room_view
def room_key(request, room):
    if request.method == "GET":
        key = RoomKey.current(room)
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
        # The room photo is encrypted with the old key too, so it goes as well.
        Message.objects.filter(room=room).delete()
        RoomKey.objects.filter(room=room).delete()
        Room.objects.filter(id=room.id).update(photo_iv="", photo_ciphertext="")
        key = RoomKey.objects.create(
            room=room,
            salt=data["salt"],
            iterations=iterations,
            check_iv=data["check_iv"],
            check_ciphertext=data["check_ciphertext"],
        )
    invalidate_room_state()
    log.warning("password of room %r changed by %r; all its messages deleted", room.name, request.user.username)
    return JsonResponse(key_json(key), status=201)


def settings_json(room, request):
    members = room.members.filter(is_active=True).order_by("username").values("username", "color")
    return {
        "room_id": room.id,
        "name": room.name,
        "retention_days": room.retention_days,
        "choices": list(Room.RETENTION_CHOICES),
        "can_edit": request.user.is_staff,
        "members": list(members),
        # changes with every new photo, so browsers know when to fetch it again
        "photo_tag": room.photo_iv,
    }


@never_cache
@api_login_required
@limit_per_user("settings", 60, HOUR)
@require_http_methods(["GET", "POST"])
@room_view
def room_settings(request, room):
    if request.method == "POST":
        if not request.user.is_staff:
            return error("only the room owner can change the settings", 403)
        data = read_json(request)
        if data is None or not ({"retention_days", "name"} & data.keys()):
            return error("invalid JSON", 400)

        changed = []
        if "retention_days" in data:
            days = data["retention_days"]
            if isinstance(days, bool) or days not in Room.RETENTION_CHOICES:
                return error("retention_days must be one of 1, 7, 30, 90 or null", 400)
            room.retention_days = days
            changed.append("retention_days")
        if "name" in data:
            name = data["name"]
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60 or "\n" in name or "\r" in name:
                return error("the name must be 1 to 60 characters on one line", 400)
            room.name = name.strip()
            changed.append("name")
        room.save(update_fields=changed)
        log.info("room %r settings %s changed by %r", room.name, changed, request.user.username)
        if "retention_days" in changed:
            # a shorter period applies at once, not at the next message
            purge_expired_messages(room=room)

    return JsonResponse(settings_json(room, request))


@never_cache
@api_login_required
@limit_per_user("photo", 20, HOUR, methods=("POST",))
@require_http_methods(["GET", "POST"])
@room_view
def room_photo(request, room):
    if request.method == "GET":
        key = RoomKey.current(room)
        if key is None or not room.photo_ciphertext:
            return JsonResponse({"key_id": None})
        return JsonResponse({"key_id": key.id, "iv": room.photo_iv, "ciphertext": room.photo_ciphertext})

    if not request.user.is_staff:
        return error("only the room owner can change the photo", 403)
    data = read_json(request)
    if data is None:
        return error("invalid JSON", 400)

    if data.get("clear") is True:
        Room.objects.filter(id=room.id).update(photo_iv="", photo_ciphertext="")
        return JsonResponse({"key_id": None})

    key = RoomKey.current(room)
    if key is None or data.get("key_id") != key.id:
        return error("the room password has changed", 409)
    try:
        b64.decode(data.get("iv"), exact=IV_BYTES)
        b64.decode(data.get("ciphertext"), min_len=GCM_TAG_BYTES + 1, max_len=PHOTO_MAX_BYTES)
    except ValueError as exc:
        return error(str(exc), 400)
    Room.objects.filter(id=room.id).update(photo_iv=data["iv"], photo_ciphertext=data["ciphertext"])
    return JsonResponse({"photo_tag": data["iv"]}, status=201)


@never_cache
@api_login_required
@limit_per_user("rooms", 600, HOUR, methods=("GET",), local=True)
@require_http_methods(["GET"])
def rooms(request):
    """The chat list: the rooms of this member and where each one stands."""
    keys = RoomKey.objects.filter(room=OuterRef("pk"))
    rows = (
        request.user.rooms
        .annotate(last_id=Max("messages__id"), has_key=Exists(keys))
        .values("id", "name", "last_id", "has_key", "photo_iv")
    )
    return JsonResponse({
        "rooms": [
            {"id": r["id"], "name": r["name"], "last_id": r["last_id"] or 0,
             "has_key": r["has_key"], "photo_tag": r["photo_iv"]}
            for r in rows
        ],
    })


@never_cache
@api_login_required
@limit_per_user("me", 30, HOUR)
@require_http_methods(["POST"])
def me(request):
    data = read_json(request)
    if data is None or "color" not in data:
        return error("invalid JSON", 400)
    color = data["color"]
    if not isinstance(color, str) or (color and not COLOR_RE.match(color)):
        return error("color must look like #1a2b3c", 400)
    request.user.color = color.lower()
    request.user.save(update_fields=["color"])
    return JsonResponse({"color": request.user.color})
