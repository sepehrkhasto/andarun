import threading
import time
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone


class Room(models.Model):
    """One chat room. Its name is the only readable text the server keeps about it.

    The members are the accounts allowed to fetch and send. Messages, the room
    photo and everything inside the chat are encrypted with the room key.
    """
    # how long messages are kept; None means forever
    RETENTION_CHOICES = (1, 7, 30, 90, None)

    name = models.CharField("نام", max_length=60)
    created_at = models.DateTimeField("ساخته‌شده در", auto_now_add=True)
    members = models.ManyToManyField(settings.AUTH_USER_MODEL, verbose_name="اعضا", related_name="rooms", blank=True)
    # accounts created later (by invite) join these rooms on their own
    auto_join = models.BooleanField("عضو شدن خودکار اعضای جدید", default=False)
    retention_days = models.PositiveSmallIntegerField("نگهداری پیام‌ها (روز)", null=True, blank=True, default=7, help_text="خالی یعنی برای همیشه")
    # the room photo: a small image encrypted with the current room key
    photo_iv = models.CharField(max_length=16, blank=True, default="")
    photo_ciphertext = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["id"]
        verbose_name = "چت‌روم"
        verbose_name_plural = "چت‌روم‌ها"

    def __str__(self):
        return self.name


class RoomKey(models.Model):
    """Public parameters of a room's password. The password never reaches the server.

    Every browser runs PBKDF2(password, salt, iterations) and gets the same
    AES-GCM key. check_iv + check_ciphertext is a fixed text encrypted with
    that key, so a browser can tell a wrong password before reading messages.
    A room has one row at a time: setting a new password replaces it.
    """
    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="keys")
    salt = models.CharField(max_length=24)              # base64 of 16 bytes
    iterations = models.PositiveIntegerField()
    check_iv = models.CharField(max_length=16)          # base64 of 12 bytes
    check_ciphertext = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Room key #{self.pk}"

    @classmethod
    def current(cls, room):
        return cls.objects.filter(room=room).order_by("-id").first()


class Message(models.Model):
    """One chat message. The server only ever sees ciphertext.

    The browser pads the text to a multiple of 256 bytes before encrypting,
    so the ciphertext length says little about the message length.
    """
    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="messages")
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
        indexes = [models.Index(fields=["room", "id"])]

    def __str__(self):
        return f"Message #{self.pk}"


# The key id of a room changes rarely but every poll needs it, so it is kept
# in this process's memory for a moment. Whoever changes a key clears the cache
# in their own process at once; other workers catch up within STATE_TTL seconds.
# Sending a message never uses this cache: it always checks the database.
STATE_TTL = 2.0
_state_lock = threading.Lock()
_state = {}     # room id -> (time, key id)


def room_key_id(room_id):
    now = time.monotonic()
    with _state_lock:
        hit = _state.get(room_id)
        if hit and now - hit[0] < STATE_TTL:
            return hit[1]
    key_id = RoomKey.objects.filter(room_id=room_id).order_by("-id").values_list("id", flat=True).first()
    with _state_lock:
        _state[room_id] = (time.monotonic(), key_id)
    return key_id


def invalidate_room_state():
    with _state_lock:
        _state.clear()


@receiver([post_save, post_delete], sender=RoomKey)
def _clear_room_state(**kwargs):
    # any change, from the API, the admin or the shell, clears the cache
    invalidate_room_state()


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def _join_default_rooms(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        for room in Room.objects.filter(auto_join=True):
            room.members.add(instance)


def retention_cutoff(room):
    """Messages older than this are deleted. None means keep forever."""
    if room.retention_days is None:
        return None
    return timezone.now() - timedelta(days=room.retention_days)


def live_messages(room):
    messages = Message.objects.filter(room=room)
    cutoff = retention_cutoff(room)
    if cutoff is not None:
        messages = messages.filter(created_at__gte=cutoff)
    return messages


_purge = {"at": 0.0}
PURGE_EVERY = 60.0


def purge_expired_messages(force=True, room=None):
    """Delete expired rows, in one room or in all of them. With force=False
    it runs at most once a minute per process (expired rows are hidden from
    polls anyway, so waiting a little only delays the physical delete)."""
    now = time.monotonic()
    if not force and now - _purge["at"] < PURGE_EVERY:
        return 0
    _purge["at"] = now
    rooms = [room] if room is not None else Room.objects.exclude(retention_days__isnull=True)
    total = 0
    for item in rooms:
        cutoff = retention_cutoff(item)
        if cutoff is not None:
            deleted, _ = Message.objects.filter(room=item, created_at__lt=cutoff).delete()
            total += deleted
    return total
