import json

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils.dateparse import parse_datetime

from accounts.models import Invite, User
from chat.models import Message, RoomKey, RoomSettings, invalidate_room_state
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
            Invite.objects.all().delete()
            User.objects.all().delete()

            users = {}
            for row in data["users"]:
                users[row["username"]] = User.objects.create(
                    username=row["username"], password=row["password"],
                    is_staff=row["is_staff"], is_superuser=row["is_superuser"],
                    is_active=row["is_active"], date_joined=parse_datetime(row["date_joined"]),
                )
            # date_joined has auto_now_add, so set it again after creation
            for row in data["users"]:
                User.objects.filter(pk=users[row["username"]].pk).update(
                    date_joined=parse_datetime(row["date_joined"]))

            for row in data["invites"]:
                invite = Invite.objects.create(
                    code_hash=row["code_hash"], expires_at=parse_datetime(row["expires_at"]),
                    used_at=parse_datetime(row["used_at"]) if row["used_at"] else None,
                    used_by=users.get(row["used_by"]),
                )
                Invite.objects.filter(pk=invite.pk).update(created_at=parse_datetime(row["created_at"]))

            key = data["room_key"]
            if key:
                made = RoomKey.objects.create(
                    salt=key["salt"], iterations=key["iterations"],
                    check_iv=key["check_iv"], check_ciphertext=key["check_ciphertext"])
                RoomKey.objects.filter(pk=made.pk).update(created_at=parse_datetime(key["created_at"]))

            room = RoomSettings.load()
            room.retention_days = data["settings"]["retention_days"]
            room.save()

            for row in data["messages"]:
                made = Message.objects.create(
                    id=row["id"], sender=users[row["sender"]],
                    iv=row["iv"], ciphertext=row["ciphertext"])
                Message.objects.filter(pk=made.pk).update(created_at=parse_datetime(row["created_at"]))

        invalidate_room_state()
        self.stdout.write(self.style.SUCCESS(
            f"restored {len(data['users'])} users and {len(data['messages'])} messages"))
