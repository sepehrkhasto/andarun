from django.core.management.base import BaseCommand

from chat.models import purge_expired_messages


class Command(BaseCommand):
    help = "Delete messages older than the room's retention period. Run it daily as a scheduled task."

    def handle(self, *args, **options):
        deleted = purge_expired_messages()
        self.stdout.write(f"Deleted {deleted} expired message(s).")
