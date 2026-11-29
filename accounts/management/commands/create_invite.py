from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError
from django.utils import timezone

from accounts.invites import generate_code, hash_code
from accounts.models import Invite, User


class Command(BaseCommand):
    help = "Create a one-time invite code. The code is printed once and never stored."

    def add_arguments(self, parser):
        parser.add_argument(
            "--hours", type=int, default=48,
            help="How long the code stays valid (default: 48 hours).",
        )

    def handle(self, *args, hours, **options):
        if not 1 <= hours <= 24 * 30:
            raise CommandError("--hours must be between 1 and 720.")

        members = User.objects.filter(is_active=True).count()
        if members >= settings.ROOM_MAX_MEMBERS:
            raise CommandError(
                f"The room is full ({members}/{settings.ROOM_MAX_MEMBERS} members)."
            )

        expires_at = timezone.now() + timedelta(hours=hours)
        for _ in range(5):
            code = generate_code()
            try:
                Invite.objects.create(code_hash=hash_code(code), expires_at=expires_at)
                break
            except IntegrityError:
                # practically impossible with 79 bits, but never reuse a hash
                continue
        else:
            raise CommandError("Could not create a unique code, try again.")

        self.stdout.write(self.style.SUCCESS(code))
        self.stdout.write(
            f"Valid until {timezone.localtime(expires_at):%Y-%m-%d %H:%M}. "
            "Send it over a private channel; it will not be shown again."
        )
