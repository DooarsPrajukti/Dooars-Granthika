from django.core.management.base import BaseCommand
from django.utils import timezone

from members.models import MemberApplication


class Command(BaseCommand):
    help = "Permanently remove identity-document blobs whose 180-day retention has expired."

    def handle(self, *args, **options):
        now = timezone.now()
        count = MemberApplication.objects.filter(
            identity_document_delete_after__lte=now,
        ).exclude(identity_document__isnull=True).update(identity_document=None)
        self.stdout.write(self.style.SUCCESS(f"Purged {count} expired application identity document(s)."))
