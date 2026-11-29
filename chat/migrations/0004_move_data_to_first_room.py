from django.conf import settings
from django.db import migrations

FIRST_ROOM_NAME = "اندرون"


def to_first_room(apps, schema_editor):
    """Everything that exists today becomes the first room: its key, its
    messages, its retention period and all current members."""
    Room = apps.get_model("chat", "Room")
    RoomKey = apps.get_model("chat", "RoomKey")
    Message = apps.get_model("chat", "Message")
    RoomSettings = apps.get_model("chat", "RoomSettings")
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))

    old = RoomSettings.objects.filter(pk=1).first()
    retention = old.retention_days if old else 7
    room = Room.objects.create(name=FIRST_ROOM_NAME, auto_join=True, retention_days=retention)
    room.members.set(User.objects.all())
    RoomKey.objects.filter(room__isnull=True).update(room=room)
    Message.objects.filter(room__isnull=True).update(room=room)


class Migration(migrations.Migration):
    """Step 2 of 3: put the existing data in the first room."""

    dependencies = [("chat", "0003_rooms")]

    operations = [migrations.RunPython(to_first_room, migrations.RunPython.noop)]
