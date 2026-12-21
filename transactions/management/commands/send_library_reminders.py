"""
Management command to synchronize overdue loans/fines and dispatch
due-soon + unpaid fine reminders across all active libraries.
"""

from django.core.management.base import BaseCommand

from transactions.fine_sync import _run_sync_once


class Command(BaseCommand):
    help = "Sync overdue loans/fines and send due-soon & overdue reminders."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force-window",
            action="store_true",
            help="Send due-soon reminders even outside the 11 AM - 11 PM window.",
        )

    def handle(self, *args, **options):
        count = _run_sync_once(bypass_window=bool(options.get("force_window")))
        self.stdout.write(self.style.SUCCESS(f"Processed {count} librar{'y' if count == 1 else 'ies'}."))
