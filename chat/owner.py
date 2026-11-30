"""Owner tools: members, invites and the backup download. Staff only.

Groups are not managed here: every member can make groups, and the maker manages them.

GET  /api/owner/    members and open invites
POST /api/owner/    {"action": "invite", "hours": 48}
                    {"action": "revoke_invite", "id": N}
                    {"action": "deactivate" | "activate", "id": N}
POST /backup/       downloads everything as one JSON file (a plain form post)

Nothing here sees a plaintext message: the backup holds the same ciphertext
the database holds.
"""
import json
import logging
from functools import wraps

from django.conf import settings
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from accounts.invites import create_invite
from accounts.models import Invite, User
from accounts.ratelimit import HOUR, limit_per_user

from .api import api_login_required, error, read_json
from .models import AccountKey, ChatRequest, KeyShare, MemberPhoto, Message, Room, RoomKey

log = logging.getLogger("andarun.security")

BACKUP_FORMAT = "andarun-backup"
BACKUP_VERSION = 4
READABLE_BACKUP_VERSIONS = (2, 3, 4)   # 2: no private chats or account keys; 3: groups still had a typed password


def staff_only(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_staff:
            return error("only the room owner can do this", 403)
        return view(request, *args, **kwargs)
    return wrapper


def overview():
    members = [
        {
            "id": u.id,
            "username": u.username,
            "is_staff": u.is_staff,
            "is_active": u.is_active,
            "color": u.color,
            "date_joined": u.date_joined.isoformat(),
        }
        for u in User.objects.order_by("date_joined")
    ]
    invites = [
        {"id": i.id, "expires_at": i.expires_at.isoformat(), "created_at": i.created_at.isoformat()}
        for i in Invite.usable().order_by("-created_at")
    ]
    return {
        "members": members,
        "invites": invites,
        "capacity": settings.ROOM_MAX_MEMBERS,
        "active": sum(1 for m in members if m["is_active"]),
    }


@never_cache
@api_login_required
@staff_only
@limit_per_user("owner", 60, HOUR)
@require_http_methods(["GET", "POST"])
def owner(request):
    if request.method == "GET":
        return JsonResponse(overview())

    data = read_json(request)
    if data is None:
        return error("invalid JSON", 400)
    action = data.get("action")
    result = {}

    if action == "invite":
        hours = data.get("hours", 48)
        if isinstance(hours, bool) or not isinstance(hours, int):
            return error("hours must be a number", 400)
        try:
            code, invite = create_invite(hours)
        except ValueError as exc:
            return error(str(exc), 400)
        log.info("invite created by %r", request.user.username)
        # the only moment the code exists in readable form
        result = {"code": code, "expires_at": invite.expires_at.isoformat()}

    elif action == "revoke_invite":
        deleted, _ = Invite.usable().filter(id=data.get("id")).delete()
        if not deleted:
            return error("no such open invite", 404)

    elif action in ("deactivate", "activate"):
        target = User.objects.filter(id=data.get("id")).first()
        if target is None:
            return error("no such member", 404)
        if target.is_staff:
            return error("the owner's account is managed from the admin site", 400)
        with transaction.atomic():
            if action == "activate" and not target.is_active:
                if User.objects.filter(is_active=True).count() >= settings.ROOM_MAX_MEMBERS:
                    return error("The room is full.", 400)
            target.is_active = action == "activate"
            target.save(update_fields=["is_active"])
        log.warning("%s %r by %r", action, target.username, request.user.username)
    else:
        return error("unknown action", 400)

    return JsonResponse({**overview(), **result})


def build_backup():
    room_rows = list(Room.objects.prefetch_related("members").order_by("id"))
    index = {room.id: n for n, room in enumerate(room_rows)}
    keys = {}
    for key in RoomKey.objects.order_by("id"):
        keys[key.room_id] = key            # the last one per room is the current one
    return {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "created_at": timezone.now().isoformat(),
        "rooms": [
            {
                "name": r.name, "kind": r.kind, "pair": r.pair, "owner": r.owner.username if r.owner_id else None,
                "auto_join": r.auto_join, "retention_days": r.retention_days,
                "created_at": r.created_at.isoformat(),
                "photo_iv": r.photo_iv, "photo_ciphertext": r.photo_ciphertext,
                "members": sorted(m.username for m in r.members.all()),
                "key": None if r.id not in keys else {
                    "salt": keys[r.id].salt, "iterations": keys[r.id].iterations,
                    "check_iv": keys[r.id].check_iv, "check_ciphertext": keys[r.id].check_ciphertext,
                    "created_at": keys[r.id].created_at.isoformat(),
                },
            }
            for r in room_rows
        ],
        # password hashes are needed to restore accounts: keep this file private
        "users": [
            {
                "username": u.username, "password": u.password,
                "is_staff": u.is_staff, "is_superuser": u.is_superuser,
                "is_active": u.is_active, "color": u.color,
                "date_joined": u.date_joined.isoformat(),
            }
            for u in User.objects.order_by("id")
        ],
        # the locked private keys (safe without the passphrase) and the profile photos
        "account_keys": [
            {
                "user": k.user.username, "public_key": k.public_key, "salt": k.salt,
                "iterations": k.iterations, "wrap_iv": k.wrap_iv, "wrapped_private": k.wrapped_private,
                "created_at": k.created_at.isoformat(),
            }
            for k in AccountKey.objects.select_related("user")
        ],
        "key_shares": [
            {"room": index[k.room_id], "user": sh.user.username, "sender": sh.sender.username,
             "iv": sh.iv, "ciphertext": sh.ciphertext}
            for k in keys.values() for sh in k.shares.select_related("user", "sender")
        ],
        "chat_requests": [
            {"sender": c.sender.username, "receiver": c.receiver.username}
            for c in ChatRequest.objects.select_related("sender", "receiver")
        ],
        "member_photos": [
            {"room": index[p.room_id], "user": p.user.username, "iv": p.iv, "ciphertext": p.ciphertext}
            for p in MemberPhoto.objects.select_related("user")
        ],
        "invites": [
            {
                "code_hash": i.code_hash, "created_at": i.created_at.isoformat(),
                "expires_at": i.expires_at.isoformat(),
                "used_at": i.used_at.isoformat() if i.used_at else None,
                "used_by": i.used_by.username if i.used_by_id else None,
            }
            for i in Invite.objects.select_related("used_by")
        ],
        "messages": [
            {
                "id": m.id, "room": index[m.room_id], "sender": m.sender.username,
                "iv": m.iv, "ciphertext": m.ciphertext, "created_at": m.created_at.isoformat(),
            }
            for m in Message.objects.select_related("sender").order_by("id")
        ],
    }


@never_cache
@api_login_required
@staff_only
@limit_per_user("backup", 10, HOUR)
@require_POST
def backup(request):
    body = json.dumps(build_backup(), ensure_ascii=False, indent=1)
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M")
    response = HttpResponse(body, content_type="application/json; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="andarun-backup-{stamp}.json"'
    log.warning("backup downloaded by %r", request.user.username)
    return response
