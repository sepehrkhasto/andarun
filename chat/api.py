"""JSON endpoints used by the room page (polling, no WebSocket).

GET  /api/rooms/                         the rooms of this member, with the latest message id of each
GET  /api/rooms/<id>/messages/?after=<id>   new messages, oldest first
GET  /api/rooms/<id>/messages/?tail=N       the latest N messages (when the room opens)
GET  /api/rooms/<id>/messages/?before=<id>  the page of messages just before <id>
POST /api/rooms/<id>/messages/           {"key_id", "iv", "ciphertext", "purge"?}
GET  /api/rooms/<id>/key/                the key's id and proof, and my locked copy of the room key
POST /api/rooms/<id>/key/                group owner: a new key {check_iv, check_ciphertext, shares, remove?} (messages are deleted)
POST /api/groups/                        make a group: {name, members, check_iv, check_ciphertext, shares}
POST /api/rooms/<id>/members/            group owner: {key_id, add: [{username, iv, ciphertext}]}; any member: {leave: true}
GET  /api/rooms/<id>/settings/           name, retention, members
POST /api/rooms/<id>/settings/           group owner: {"retention_days"?, "name"?} or {"delete": "<name>"}
GET  /api/rooms/<id>/photo/              the encrypted room photo
POST /api/rooms/<id>/photo/              group owner: {"key_id", "iv", "ciphertext"} or {"clear": true}
POST /api/me/                            {"color": "#rrggbb" or ""}
GET  /api/account-key/                   my key pair: the public key and the locked private key
POST /api/account-key/                   make it (once): {"public_key", "salt", "iterations", "wrap_iv", "wrapped_private"}
GET  /api/user-key/?username=            the public key of a member
GET  /api/people/                        every member, and how I stand with each (chat, request sent, request received)
POST /api/requests/                      {"action": send|accept|decline|cancel, "username"}: asking for a private chat
POST /api/dm/                            {"username"}: open the private chat that already exists
POST /api/saved/                         my saved messages room (made if missing)
GET  /api/rooms/<id>/member-photos/      the members' photos as this room sees them (encrypted)
POST /api/rooms/<id>/member-photos/      my photo in this room: {"key_id", "iv", "ciphertext"} or {"clear": true}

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
from django.contrib.auth import get_user_model

from .models import (
    AccountKey, ChatRequest, KeyShare, MemberPhoto, Message, Room, RoomKey, invalidate_room_state,
    live_messages, purge_expired_messages, room_key_id,
)

log = logging.getLogger("andarun.security")

PAGE_SIZE = 100
IV_BYTES = 12           # the size AES-GCM is designed for
SALT_BYTES = 16
GCM_TAG_BYTES = 16      # AES-GCM adds a 16-byte tag to every ciphertext
PAD_BLOCK = 256         # the browser pads plaintext to a multiple of this
PHOTO_MAX_BYTES = 60_000   # an encrypted room photo (the browser shrinks it first)
MEMBER_PHOTO_MAX_BYTES = 30_000   # a profile photo as one room sees it (128 px, shrunk by the browser)
PUBLIC_KEY_BYTES = 65      # an uncompressed P-256 point
WRAPPED_MAX_BYTES = 300    # a PKCS8 P-256 private key plus its GCM tag is about 170
GROUP_KEY_BYTES = 32       # a locked AES-256 key is 32 bytes plus the 16-byte tag
MAX_PENDING_REQUESTS = 10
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


def share_json(key, user):
    share = KeyShare.objects.filter(key=key, user=user).select_related("sender").first()
    if share is None:
        return None
    return {"from": share.sender.username, "iv": share.iv, "ciphertext": share.ciphertext}


def clean_shares(shares, usernames):
    """Check a list of locked key copies: exactly one per wanted username, well formed.
    Returns {username: (iv, ciphertext)} or an error message."""
    if not isinstance(shares, list) or len(shares) > 200:
        return "shares must be a list"
    out = {}
    for item in shares:
        if not isinstance(item, dict) or not isinstance(item.get("username"), str):
            return "invalid share"
        try:
            b64.decode(item.get("iv"), exact=IV_BYTES)
            b64.decode(item.get("ciphertext"), exact=GROUP_KEY_BYTES + GCM_TAG_BYTES)
        except ValueError as exc:
            return str(exc)
        if item["username"] in out:
            return "duplicate share"
        out[item["username"]] = (item["iv"], item["ciphertext"])
    if set(out) != set(usernames):
        return "there must be one share for each member"
    return out


def usable_members(usernames):
    """Active accounts that already have an account key, by username; None when one is missing."""
    User = get_user_model()
    users = list(User.objects.filter(username__in=usernames, is_active=True))
    if len(users) != len(set(usernames)):
        return None
    have = set(AccountKey.objects.filter(user__in=users).values_list("user_id", flat=True))
    if any(u.id not in have for u in users):
        return None
    return users


def new_group_key(room, sender, proof, shares, users):
    """Replace the room's key. Old messages cannot be read with the new key, so they go,
    and so do the room photo and profile photos, which were encrypted with the old one."""
    Message.objects.filter(room=room).delete()
    RoomKey.objects.filter(room=room).delete()
    MemberPhoto.objects.filter(room=room).delete()
    Room.objects.filter(id=room.id).update(photo_iv="", photo_ciphertext="")
    key = RoomKey.objects.create(
        room=room, salt="", iterations=0, check_iv=proof["check_iv"], check_ciphertext=proof["check_ciphertext"],
    )
    by_name = {u.username: u for u in users}
    KeyShare.objects.bulk_create([
        KeyShare(key=key, user=by_name[name], sender=sender, iv=iv, ciphertext=ct)
        for name, (iv, ct) in shares.items()
    ])
    return key


def read_proof(data):
    try:
        b64.decode(data.get("check_iv"), exact=IV_BYTES)
        b64.decode(data.get("check_ciphertext"), min_len=GCM_TAG_BYTES + 1, max_len=80)
    except ValueError as exc:
        return str(exc)
    return {"check_iv": data["check_iv"], "check_ciphertext": data["check_ciphertext"]}


@never_cache
@api_login_required
@limit_per_user("room-key", 30, HOUR, methods=("POST",))
@require_http_methods(["GET", "POST"])
@room_view
def room_key(request, room):
    if request.method == "GET":
        key = RoomKey.current(room)
        # no key yet is a normal state (a private chat nobody opened), not an error
        if key is None:
            return JsonResponse({"key_id": None})
        return JsonResponse({**key_json(key), "share": share_json(key, request.user)})

    data = read_json(request)
    if data is None:
        return error("invalid JSON", 400)

    if room.kind != Room.GROUP:
        return set_private_key(request, room, data)
    if room.owner_id != request.user.id:
        return error("only the group's owner can change its key", 403)

    proof = read_proof(data)
    if isinstance(proof, str):
        return error(proof, 400)
    remove = data.get("remove", [])
    if not isinstance(remove, list) or not all(isinstance(n, str) for n in remove) or request.user.username in remove:
        return error("invalid remove list", 400)
    remaining = [m.username for m in room.members.filter(is_active=True) if m.username not in remove]
    shares = clean_shares(data.get("shares"), remaining)
    if isinstance(shares, str):
        return error(shares, 400)
    users = usable_members(remaining)
    if users is None:
        return error("every member needs an account key", 400)

    with transaction.atomic():
        if remove:
            room.members.remove(*room.members.filter(username__in=remove))
        key = new_group_key(room, request.user, proof, shares, users)
    invalidate_room_state()
    log.warning("key of group %r changed by %r; all its messages deleted", room.name, request.user.username)
    return JsonResponse({**key_json(key), "share": share_json(key, request.user)}, status=201)


@never_cache
@api_login_required
@limit_per_user("groups", 10, HOUR)
@require_http_methods(["POST"])
def groups(request):
    """Any member can make a group: they pick the people and lock a fresh key for each of them."""
    data = read_json(request)
    if data is None:
        return error("invalid JSON", 400)
    name = data.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60 or "\n" in name or "\r" in name:
        return error("the name must be 1 to 60 characters on one line", 400)
    names = data.get("members")
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names) or len(names) > 100:
        return error("members must be a list of usernames", 400)
    everyone = sorted(set(names) | {request.user.username})
    if len(everyone) > settings.ROOM_MAX_MEMBERS:
        return error(f"at most {settings.ROOM_MAX_MEMBERS} members", 400)
    if Room.objects.filter(kind=Room.GROUP, owner=request.user).count() >= settings.MAX_ROOMS:
        return error(f"at most {settings.MAX_ROOMS} groups", 400)
    proof = read_proof(data)
    if isinstance(proof, str):
        return error(proof, 400)
    shares = clean_shares(data.get("shares"), everyone)
    if isinstance(shares, str):
        return error(shares, 400)
    users = usable_members(everyone)
    if users is None:
        return error("every member needs an account key", 400)
    with transaction.atomic():
        room = Room.objects.create(
            name=name.strip(), kind=Room.GROUP, owner=request.user, retention_days=settings.MESSAGE_RETENTION_DAYS,
        )
        room.members.set(users)
        new_group_key(room, request.user, proof, shares, users)
    invalidate_room_state()
    log.info("group %r made by %r", room.name, request.user.username)
    return JsonResponse(room_json(room, request.user), status=201)


@never_cache
@api_login_required
@limit_per_user("members", 60, HOUR)
@require_http_methods(["POST"])
@room_view
def room_members(request, room):
    if room.kind != Room.GROUP:
        return error("only groups have members to manage", 400)
    data = read_json(request)
    if data is None:
        return error("invalid JSON", 400)
    if data.get("leave") is True:
        if room.owner_id == request.user.id:
            return error("the owner cannot leave; delete the group instead", 400)
        room.members.remove(request.user)
        MemberPhoto.objects.filter(room=room, user=request.user).delete()
        return JsonResponse({"left": True})
    if room.owner_id != request.user.id:
        return error("only the group's owner can add people", 403)
    key = RoomKey.current(room)
    if key is None or data.get("key_id") != key.id:
        return error("the group's key has changed", 409)
    add = data.get("add")
    if not isinstance(add, list) or not add:
        return error("add must be a list", 400)
    wanted = [i.get("username") for i in add if isinstance(i, dict)]
    if not all(isinstance(n, str) for n in wanted) or len(wanted) != len(add):
        return error("invalid add list", 400)
    shares = clean_shares(add, wanted)
    if isinstance(shares, str):
        return error(shares, 400)
    current = set(room.members.filter(is_active=True).values_list("username", flat=True))
    wanted = [n for n in wanted if n not in current]
    if len(current) + len(wanted) > settings.ROOM_MAX_MEMBERS:
        return error(f"at most {settings.ROOM_MAX_MEMBERS} members", 400)
    users = usable_members(wanted)
    if users is None:
        return error("every member needs an account key", 400)
    with transaction.atomic():
        room.members.add(*users)
        KeyShare.objects.bulk_create([
            KeyShare(key=key, user=u, sender=request.user, iv=shares[u.username][0], ciphertext=shares[u.username][1])
            for u in users
        ])
    return JsonResponse({"added": [u.username for u in users]}, status=201)


def set_private_key(request, room, data):
    """The first browser to open a private chat (or saved messages) stores the proof
    that the key it derived is the right one. There is no password and no PBKDF2:
    the key comes from the members' account keys. A second POST only reads the
    existing proof back, unless "rekey" is set (a member's key pair changed)."""
    existing = RoomKey.current(room)
    if existing is not None and data.get("rekey") is not True:
        return JsonResponse(key_json(existing))
    try:
        b64.decode(data.get("check_iv"), exact=IV_BYTES)
        b64.decode(data.get("check_ciphertext"), min_len=GCM_TAG_BYTES + 1, max_len=80)
    except ValueError as exc:
        return error(str(exc), 400)
    with transaction.atomic():
        Message.objects.filter(room=room).delete()
        RoomKey.objects.filter(room=room).delete()
        MemberPhoto.objects.filter(room=room).delete()
        key = RoomKey.objects.create(
            room=room, salt="", iterations=0,
            check_iv=data["check_iv"], check_ciphertext=data["check_ciphertext"],
        )
    invalidate_room_state()
    return JsonResponse(key_json(key), status=201)


def settings_json(room, request):
    photo_tags = dict(MemberPhoto.objects.filter(room=room).values_list("user__username", "iv"))
    members = [
        {**m, "photo_tag": photo_tags.get(m["username"], "")}
        for m in room.members.filter(is_active=True).order_by("username").values("username", "color")
    ]
    return {
        "room_id": room.id,
        "kind": room.kind,
        "name": room.title_for(request.user),
        "retention_days": room.retention_days,
        "choices": list(Room.RETENTION_CHOICES),
        "can_edit": room.kind == Room.GROUP and room.owner_id == request.user.id,
        "owner": room.owner.username if room.owner_id else "",
        "members": members,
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
        if room.kind != Room.GROUP or room.owner_id != request.user.id:
            return error("only the group's owner can change the settings", 403)
        data = read_json(request)
        if data is None or not ({"retention_days", "name", "delete"} & data.keys()):
            return error("invalid JSON", 400)
        if "delete" in data:
            if data["delete"] != room.name:
                return error("type the group name to confirm", 400)
            log.warning("group %r deleted by %r", room.name, request.user.username)
            room.delete()
            invalidate_room_state()
            return JsonResponse({"deleted": True})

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

    if room.kind != Room.GROUP or room.owner_id != request.user.id:
        return error("only the group's owner can change the photo", 403)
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
    rows = list(
        request.user.rooms
        .annotate(last_id=Max("messages__id"), has_key=Exists(keys))
        .values("id", "name", "kind", "last_id", "has_key", "photo_iv")
    )
    # a private chat is called by the other person's name
    peers = {}
    dm_ids = [r["id"] for r in rows if r["kind"] == Room.DM]
    if dm_ids:
        through = Room.members.through
        peers = dict(
            through.objects.filter(room_id__in=dm_ids).exclude(user_id=request.user.id)
            .values_list("room_id", "user__username")
        )
    def title(r):
        if r["kind"] == Room.SAVED:
            return Room.SAVED_NAME
        return peers.get(r["id"], "؟") if r["kind"] == Room.DM else r["name"]
    return JsonResponse({
        "rooms": [
            {"id": r["id"], "name": title(r), "kind": r["kind"], "last_id": r["last_id"] or 0,
             "has_key": r["has_key"], "photo_tag": r["photo_iv"]}
            for r in rows
        ],
        # asking for a private chat: who asked me, and whom I asked
        "requests": {
            "incoming": list(ChatRequest.objects.filter(receiver=request.user, sender__is_active=True)
                             .order_by("created_at").values_list("sender__username", flat=True)),
            "outgoing": list(ChatRequest.objects.filter(sender=request.user, receiver__is_active=True)
                             .order_by("created_at").values_list("receiver__username", flat=True)),
        },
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


# ---------- account key, private chats, saved messages, profile photos ----------

def account_key_json(key):
    return {
        "exists": True, "public_key": key.public_key, "salt": key.salt, "iterations": key.iterations,
        "wrap_iv": key.wrap_iv, "wrapped_private": key.wrapped_private,
    }


@never_cache
@api_login_required
@limit_per_user("account-key", 20, HOUR)
@require_http_methods(["GET", "POST"])
def account_key(request):
    key = AccountKey.objects.filter(user=request.user).first()
    if request.method == "GET":
        return JsonResponse(account_key_json(key) if key else {"exists": False})
    if key is not None:
        # a second key would make every private chat and saved message unreadable
        return error("you already have an account key", 409)
    data = read_json(request)
    if data is None:
        return error("invalid JSON", 400)
    iterations = data.get("iterations")
    if (
        not isinstance(iterations, int) or isinstance(iterations, bool)
        or not settings.PBKDF2_MIN_ITERATIONS <= iterations <= 10_000_000
    ):
        return error("iterations out of range", 400)
    try:
        b64.decode(data.get("public_key"), exact=PUBLIC_KEY_BYTES)
        b64.decode(data.get("salt"), exact=SALT_BYTES)
        b64.decode(data.get("wrap_iv"), exact=IV_BYTES)
        b64.decode(data.get("wrapped_private"), min_len=GCM_TAG_BYTES + 1, max_len=WRAPPED_MAX_BYTES)
    except ValueError as exc:
        return error(str(exc), 400)
    key = AccountKey.objects.create(
        user=request.user, public_key=data["public_key"], salt=data["salt"], iterations=iterations,
        wrap_iv=data["wrap_iv"], wrapped_private=data["wrapped_private"],
    )
    log.info("account key made by %r", request.user.username)
    return JsonResponse(account_key_json(key), status=201)


def private_room_between(user, other):
    low, high = sorted((user.id, other.id))
    return Room.objects.filter(pair=f"{low}:{high}").first()


@never_cache
@api_login_required
@limit_per_user("user-key", 120, HOUR)
@require_http_methods(["GET"])
def user_key(request):
    """The public key of a member (every member can look at the others: a key is not a secret)."""
    User = get_user_model()
    other = User.objects.filter(username=request.GET.get("username", ""), is_active=True).first()
    if other is None:
        return error("no such person", 404)
    key = AccountKey.objects.filter(user=other).first()
    return JsonResponse({"username": other.username, "public_key": key.public_key if key else None})


def room_json(room, user):
    return {"id": room.id, "kind": room.kind, "name": room.title_for(user)}


def find_active(username):
    return get_user_model().objects.filter(username=username, is_active=True).first() if isinstance(username, str) else None


@never_cache
@api_login_required
@limit_per_user("people", 300, HOUR, methods=("GET",), local=True)
@require_http_methods(["GET"])
def people(request):
    """Everyone in the app, and where I stand with each person."""
    User = get_user_model()
    others = list(User.objects.filter(is_active=True).exclude(id=request.user.id).order_by("username"))
    has_key = set(AccountKey.objects.values_list("user_id", flat=True))
    sent = set(ChatRequest.objects.filter(sender=request.user).values_list("receiver_id", flat=True))
    received = set(ChatRequest.objects.filter(receiver=request.user).values_list("sender_id", flat=True))
    chats = {}
    for room in request.user.rooms.filter(kind=Room.DM).prefetch_related("members"):
        for m in room.members.all():
            if m.id != request.user.id:
                chats[m.id] = room.id
    def state(u):
        if u.id in chats:
            return "chat"
        return "received" if u.id in received else "sent" if u.id in sent else "none"
    return JsonResponse({"people": [
        {"username": u.username, "color": u.color, "has_key": u.id in has_key, "state": state(u), "room": chats.get(u.id)}
        for u in others
    ]})


@never_cache
@api_login_required
@limit_per_user("requests", 40, HOUR)
@require_http_methods(["POST"])
def chat_requests(request):
    data = read_json(request)
    if data is None or data.get("action") not in ("send", "accept", "decline", "cancel"):
        return error("invalid JSON", 400)
    other = find_active(data.get("username"))
    if other is None or other.id == request.user.id:
        return error("no such person", 404)
    action = data["action"]
    existing = private_room_between(request.user, other)

    if action in ("send", "accept"):
        if existing is not None:
            ChatRequest.objects.filter(sender__in=[request.user, other], receiver__in=[request.user, other]).delete()
            return JsonResponse(room_json(existing, request.user))
        incoming = ChatRequest.objects.filter(sender=other, receiver=request.user)
        if action == "send" and not incoming.exists():
            # asking twice changes nothing; many open requests are refused
            if ChatRequest.objects.filter(sender=request.user).count() >= MAX_PENDING_REQUESTS \
                    and not ChatRequest.objects.filter(sender=request.user, receiver=other).exists():
                return error("too many open requests", 429)
            ChatRequest.objects.get_or_create(sender=request.user, receiver=other)
            return JsonResponse({"state": "sent"}, status=201)
        if action == "accept" and not incoming.exists():
            return error("no such request", 404)
        # accepted (or both asked at once): the private chat starts
        with transaction.atomic():
            low, high = sorted((request.user.id, other.id))
            room, created = Room.objects.get_or_create(
                pair=f"{low}:{high}", defaults={"kind": Room.DM, "retention_days": Room.DM_RETENTION_DAYS},
            )
            if created:
                room.members.set([request.user, other])
            ChatRequest.objects.filter(sender__in=[request.user, other], receiver__in=[request.user, other]).delete()
        return JsonResponse(room_json(room, request.user), status=201)

    if action == "decline":
        ChatRequest.objects.filter(sender=other, receiver=request.user).delete()
    else:
        ChatRequest.objects.filter(sender=request.user, receiver=other).delete()
    return JsonResponse({"state": "none"})


@never_cache
@api_login_required
@limit_per_user("dm", 60, HOUR)
@require_http_methods(["POST"])
def dm(request):
    """Open a private chat that exists. A new one starts only when a request is accepted."""
    data = read_json(request)
    if data is None or not isinstance(data.get("username"), str):
        return error("invalid JSON", 400)
    other = find_active(data["username"])
    room = private_room_between(request.user, other) if other and other.id != request.user.id else None
    if room is None or not room.members.filter(id=request.user.id).exists():
        return error("no such chat", 404)
    return JsonResponse(room_json(room, request.user))


@never_cache
@api_login_required
@limit_per_user("saved", 30, HOUR)
@require_http_methods(["POST"])
def saved(request):
    room, created = Room.objects.get_or_create(
        pair=f"s:{request.user.id}",
        defaults={"kind": Room.SAVED, "retention_days": None},
    )
    if created:
        room.members.set([request.user])
    return JsonResponse(room_json(room, request.user), status=201 if created else 200)


@never_cache
@api_login_required
@limit_per_user("member-photos", 60, HOUR, methods=("POST",))
@require_http_methods(["GET", "POST"])
@room_view
def member_photos(request, room):
    key = RoomKey.current(room)
    if request.method == "GET":
        if key is None:
            return JsonResponse({"key_id": None, "photos": []})
        rows = MemberPhoto.objects.filter(room=room, user__is_active=True).values("user__username", "iv", "ciphertext")
        return JsonResponse({
            "key_id": key.id,
            "photos": [{"username": r["user__username"], "iv": r["iv"], "ciphertext": r["ciphertext"]} for r in rows],
        })
    data = read_json(request)
    if data is None:
        return error("invalid JSON", 400)
    if data.get("clear") is True:
        MemberPhoto.objects.filter(room=room, user=request.user).delete()
        return JsonResponse({"photo_tag": ""})
    if key is None or data.get("key_id") != key.id:
        return error("the room password has changed", 409)
    try:
        b64.decode(data.get("iv"), exact=IV_BYTES)
        b64.decode(data.get("ciphertext"), min_len=GCM_TAG_BYTES + 1, max_len=MEMBER_PHOTO_MAX_BYTES)
    except ValueError as exc:
        return error(str(exc), 400)
    MemberPhoto.objects.update_or_create(
        room=room, user=request.user, defaults={"iv": data["iv"], "ciphertext": data["ciphertext"]},
    )
    return JsonResponse({"photo_tag": data["iv"]}, status=201)
