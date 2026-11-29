from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.invites import create_invite


class Command(BaseCommand):
    help = "Create a one-time invite code. The code is printed once and never stored."

    def add_arguments(self, parser):
        parser.add_argument(
            "--hours", type=int, default=48,
            help="How long the code stays valid (default: 48 hours).",
        )

    def handle(self, *args, hours, **options):
        try:
            code, invite = create_invite(hours)
        except ValueError as error:
            raise CommandError(str(error))
        self.stdout.write(self.style.SUCCESS(code))
        self.stdout.write(
            f"Valid until {timezone.localtime(invite.expires_at):%Y-%m-%d %H:%M}. "
            "Send it over a private channel; it will not be shown again."
        )
