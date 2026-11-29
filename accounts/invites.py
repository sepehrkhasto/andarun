"""Invite codes: generated, shown once, and stored only as a hash.

A code is 16 characters from an alphabet without look-alike characters
(no I, L, O, 0 or 1), about 79 bits of randomness. Because the code is
already random, a plain SHA-256 is enough to store it: a stolen database
does not reveal any code that is still unused.
"""
import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError
from django.utils import timezone

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 16
GROUP = 4


def generate_code():
    raw = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
    # XXXX-XXXX-XXXX-XXXX is easier to read out or type
    return "-".join(raw[i:i + GROUP] for i in range(0, CODE_LENGTH, GROUP))


def normalize_code(code):
    # accept lowercase, spaces and dashes, so a pasted code always works
    return "".join(ch for ch in code.upper() if ch in ALPHABET)


def hash_code(code):
    return hashlib.sha256(normalize_code(code).encode()).hexdigest()


def create_invite(hours=48):
    """Create one invite. Returns (code, invite); the code exists only in this return value.

    Raises ValueError with a readable message if the room is full or the
    period is out of range. Used by both the command line and the owner panel.
    """
    from .models import Invite, User

    if not 1 <= hours <= 24 * 30:
        raise ValueError("hours must be between 1 and 720")
    members = User.objects.filter(is_active=True).count()
    if members >= settings.ROOM_MAX_MEMBERS:
        raise ValueError(f"The room is full ({members}/{settings.ROOM_MAX_MEMBERS} members).")
    expires_at = timezone.now() + timedelta(hours=hours)
    for _ in range(5):
        code = generate_code()
        try:
            return code, Invite.objects.create(code_hash=hash_code(code), expires_at=expires_at)
        except IntegrityError:
            continue   # practically impossible with 79 bits, but never reuse a hash
    raise ValueError("Could not create a unique code, try again.")
