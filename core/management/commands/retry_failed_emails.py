from django.core.management.base import BaseCommand

from core.email_service import retry_due_email_deliveries


class Command(BaseCommand):
    help = "Retry persisted failed email deliveries whose backoff period has elapsed."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        delivered = retry_due_email_deliveries(options["limit"])
        self.stdout.write(self.style.SUCCESS(f"Successfully retried {delivered} email delivery(s)."))
