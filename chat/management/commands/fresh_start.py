"""Empty the database for a clean start: every chat, message, key, request and every
account except the owner accounts (staff). Invite codes are kept.

    python manage.py fresh_start --yes
"""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from chat.models import AccountKey, ChatRequest, KeyShare, MemberPhoto, Message, Room, RoomKey


class Command(BaseCommand):
    help = "Delete all chats, keys and non-staff accounts (keeps staff accounts and invite codes)."

    def add_arguments(self, parser):
        parser.add_argument("--keep-accounts", action="store_true", help="keep every account, delete only chats and keys")
        parser.add_argument("--yes", action="store_true", help="really do it")

    def handle(self, *args, **options):
        if not options["yes"]:
            raise CommandError("this deletes data for good; run again with --yes")
        User = get_user_model()
        with transaction.atomic():
            for model in (Message, KeyShare, RoomKey, MemberPhoto, ChatRequest, AccountKey, Room):
                model.objects.all().delete()
            gone = 0
            if not options["keep_accounts"]:
                gone, _ = User.objects.filter(is_staff=False, is_superuser=False).delete()
        self.stdout.write(f"done: chats and keys deleted, {gone} rows of non-staff accounts deleted")
