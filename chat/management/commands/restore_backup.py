import json

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils.dateparse import parse_datetime

from accounts.models import Invite, User
from chat.models import Message, Room, RoomKey, invalidate_room_state
from chat.owner import BACKUP_FORMAT, BACKUP_VERSION


class Command(BaseCommand):
    help = "Restore a backup file made by the owner panel. Refuses a database that already has data unless --replace is given."

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--replace", action="store_true",
                            help="delete everything now in the database first")

    def handle(self, *args, path, replace, **options):
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as error:
            raise CommandError(f"cannot read the file: {error}")
        if data.get("format") != BACKUP_FORMAT or data.get("version") != BACKUP_VERSION:
            raise CommandError("this is not a backup this version can read")

        if (User.objects.exists() or Message.objects.exists()) and not replace:
            raise CommandError("the database already has data; use --replace to overwrite it")

        with transaction.atomic():
            Message.objects.all().delete()
            RoomKey.objects.all().delete()
            Room.objects.all().delete()
            Invite.objects.all().delete()
            User.objects.all().delete()

            users = {}
            for row in data["users"]:
                user = User.objects.create(
                    username=row["username"], password=row["password"],
                    is_staff=row["is_staff"], is_superuser=row["is_superuser"],
                    is_active=row["is_active"], color=row.get("color", ""),
                )
                # date_joined has auto_now_add, so set it after creation
                User.objects.filter(pk=user.pk).update(date_joined=parse_datetime(row["date_joined"]))
                users[row["username"]] = user

            for row in data["invites"]:
                invite = Invite.objects.create(
                    code_hash=row["code_hash"], expires_at=parse_datetime(row["expires_at"]),
                    used_at=parse_datetime(row["used_at"]) if row["used_at"] else None,
                    used_by=users.get(row["used_by"]),
                )
                Invite.objects.filter(pk=invite.pk).update(created_at=parse_datetime(row["created_at"]))

            rooms = []
            for row in data["rooms"]:
                room = Room.objects.create(
                    name=row["name"], auto_join=row["auto_join"], retention_days=row["retention_days"],
                    photo_iv=row["photo_iv"], photo_ciphertext=row["photo_ciphertext"],
                )
                Room.objects.filter(pk=room.pk).update(created_at=parse_datetime(row["created_at"]))
                room.members.set([users[name] for name in row["members"]])
                key = row["key"]
                if key:
                    made = RoomKey.objects.create(
                        room=room, salt=key["salt"], iterations=key["iterations"],
                        check_iv=key["check_iv"], check_ciphertext=key["check_ciphertext"])
                    RoomKey.objects.filter(pk=made.pk).update(created_at=parse_datetime(key["created_at"]))
                rooms.append(room)

            for row in data["messages"]:
                made = Message.objects.create(
                    id=row["id"], room=rooms[row["room"]], sender=users[row["sender"]],
                    iv=row["iv"], ciphertext=row["ciphertext"])
                Message.objects.filter(pk=made.pk).update(created_at=parse_datetime(row["created_at"]))

        invalidate_room_state()
        self.stdout.write(self.style.SUCCESS(
            f"restored {len(data['users'])} users, {len(data['rooms'])} rooms and {len(data['messages'])} messages"))
