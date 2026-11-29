import threading
import time
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone


class RoomKey(models.Model):
    """Public parameters of the room password. The password never reaches the server.

    Every browser runs PBKDF2(password, salt, iterations) and gets the same
    AES-GCM key. check_iv + check_ciphertext is a fixed text encrypted with
    that key, so a browser can tell a wrong password before reading messages.
    There is only one row at a time: setting a new password replaces it.
    """
    salt = models.CharField(max_length=24)              # base64 of 16 bytes
    iterations = models.PositiveIntegerField()
    check_iv = models.CharField(max_length=16)          # base64 of 12 bytes
    check_ciphertext = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Room key #{self.pk}"

    @classmethod
    def current(cls):
        return cls.objects.order_by("-id").first()


class RoomSettings(models.Model):
    """Room options the owner can change from the chat. Always one row (pk=1)."""

    # how long messages are kept; None means forever
    RETENTION_CHOICES = (1, 7, 30, 90, None)
    retention_days = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        verbose_name_plural = "room settings"

    def __str__(self):
        return "Room settings"

    @classmethod
    def load(cls):
        room, _ = cls.objects.get_or_create(
            pk=1, defaults={"retention_days": settings.MESSAGE_RETENTION_DAYS},
        )
        return room


class Message(models.Model):
    """One chat message. The server only ever sees ciphertext.

    The browser pads the text to a multiple of 256 bytes before encrypting,
    so the ciphertext length says little about the message length.
    """
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    # unique: the same IV twice under one key would break AES-GCM, and it makes
    # a retried POST safe (the server recognises a message it already stored)
    iv = models.CharField(max_length=16, unique=True)   # base64 of 12 bytes
    ciphertext = models.TextField()                     # base64
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"Message #{self.pk}"


# The key id and the retention period change rarely but are needed by every
# poll. They are kept in this process's memory for a moment so a poll does not
# have to ask the database for them. Whoever changes them clears the cache in
# their own process at once; other workers catch up within STATE_TTL seconds.
# Sending a message never uses this cache: it always checks the database.
STATE_TTL = 2.0
_state_lock = threading.Lock()
_state = {"at": 0.0, "key_id": None, "retention_days": None}


def room_state():
    """(key_id or None, retention_days or None), at most STATE_TTL seconds old."""
    now = time.monotonic()
    with _state_lock:
        if now - _state["at"] < STATE_TTL:
            return _state["key_id"], _state["retention_days"]
    key_id = RoomKey.objects.order_by("-id").values_list("id", flat=True).first()
    days = RoomSettings.load().retention_days
    with _state_lock:
        _state.update(at=time.monotonic(), key_id=key_id, retention_days=days)
    return key_id, days


def invalidate_room_state():
    with _state_lock:
        _state["at"] = 0.0


@receiver([post_save, post_delete], sender=RoomKey)
@receiver([post_save, post_delete], sender=RoomSettings)
def _clear_room_state(**kwargs):
    # any change, from the API, the admin or the shell, clears the cache
    invalidate_room_state()


def retention_cutoff(days=...):
    """Messages older than this are deleted. None means keep forever."""
    if days is ...:
        days = RoomSettings.load().retention_days
    if days is None:
        return None
    return timezone.now() - timedelta(days=days)


def live_messages(days=...):
    cutoff = retention_cutoff(days)
    messages = Message.objects.all()
    if cutoff is not None:
        messages = messages.filter(created_at__gte=cutoff)
    return messages


_purge = {"at": 0.0}
PURGE_EVERY = 60.0


def purge_expired_messages(force=True):
    """Delete expired rows. With force=False it runs at most once a minute
    per process (expired rows are hidden from polls anyway, so waiting a
    little only delays the physical delete)."""
    now = time.monotonic()
    if not force and now - _purge["at"] < PURGE_EVERY:
        return 0
    _purge["at"] = now
    cutoff = retention_cutoff()
    if cutoff is None:
        return 0
    deleted, _ = Message.objects.filter(created_at__lt=cutoff).delete()
    return deleted
