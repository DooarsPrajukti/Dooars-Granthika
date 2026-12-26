from django.core.management.base import BaseCommand
from django.db.models import Count
from django.utils import timezone

from portal.models import BookPreBooking
from portal.services import expire_stale_prebookings


class Command(BaseCommand):
    help = "Expire ready pre-bookings whose pickup hold date has passed. Schedule daily."

    def handle(self, *args, **options):
        groups = BookPreBooking.objects.filter(
            status=BookPreBooking.STATUS_READY,
            expires_at__lt=timezone.localdate(),
        ).values("library_id", "book_id").annotate(total=Count("pk"))
        expired = 0
        for group in groups.iterator():
            booking = BookPreBooking.objects.select_related("library", "book").filter(
                library_id=group["library_id"], book_id=group["book_id"],
            ).first()
            if booking:
                expired += expire_stale_prebookings(booking.library, booking.book)
        self.stdout.write(self.style.SUCCESS(f"Expired {expired} pre-booking(s)."))
