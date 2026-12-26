"""
api/portal_views.py
───────────────────
Fast DRF ViewSets & APIViews for Student, Teacher, and Rural/Urban Member Portals.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Avg, Count, Q, Sum
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema

from books.models import Book, BookCopy
from core.realtime import publish_live_update
from finance.models import Fine, Payment
from members.views import _build_blocking_reasons
from portal.models import (
    BookAcquisitionRequest,
    BookPreBooking,
    BookReview,
    Classroom,
    ClearanceRequest,
    PortalNotification,
    StudyMaterial,
)
from portal.services import assign_copy_for_prebooking, create_portal_notification, expire_stale_prebookings
from subscriptions.features import library_has_feature
from transactions.models import Transaction

from .permissions import IsPortalMember
from .serializers import (
    BookAcquisitionRequestSerializer,
    BookPreBookingSerializer,
    BookReviewSerializer,
    BookSerializer,
    ClassroomSerializer,
    ClearanceRequestSerializer,
    FineSerializer,
    PaymentSerializer,
    PortalNotificationSerializer,
    StudyMaterialSerializer,
    TransactionSerializer,
)


class PortalBookViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = BookSerializer
    permission_classes = [IsPortalMember]

    def get_queryset(self):
        lib = self.request.user.member_profile.owner.library
        qs = (
            Book.objects.filter(owner=lib.user)
            .select_related("category")
            .annotate(
                ann_total_copies=Count("copies", distinct=True),
                ann_avail_copies=Count("copies", filter=Q(copies__status=BookCopy.Status.AVAILABLE), distinct=True),
                ann_borrowed_copies=Count("copies", filter=Q(copies__status=BookCopy.Status.BORROWED), distinct=True),
                avg_rating=Avg("reviews__rating"),
                review_count=Count("reviews", distinct=True),
            )
            .order_by("title")
        )
        q = (self.request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(Q(title__icontains=q) | Q(author__icontains=q) | Q(isbn__icontains=q))
        return qs

    @action(detail=True, methods=["post"])
    def prebook(self, request, pk=None):
        member = request.user.member_profile
        lib = member.owner.library

        if not library_has_feature(lib, "advance_booking"):
            return Response(
                {"detail": "Advance booking is not enabled on this library's plan."},
                status=status.HTTP_403_FORBIDDEN,
            )

        book = self.get_object()

        existing = BookPreBooking.objects.filter(
            library=lib,
            book=book,
            member=member,
            status__in=(
                BookPreBooking.STATUS_PENDING,
                BookPreBooking.STATUS_READY,
            ),
        ).first()

        if existing:
            return Response(BookPreBookingSerializer(existing).data)

        expire_stale_prebookings(lib, book)

        avail = book.available_copy_count
        ready_cnt = BookPreBooking.objects.filter(
            library=lib,
            book=book,
            status=BookPreBooking.STATUS_READY,
        ).count()

        if avail > 0 and ready_cnt < avail:
            cp = assign_copy_for_prebooking(
                lib, book, prefer_available=True
            )
            expires_at = date.today() + timedelta(days=3)

            pb = BookPreBooking.objects.create(
                library=lib,
                book=book,
                book_copy=cp,
                member=member,
                status=BookPreBooking.STATUS_READY,
                notified_at=timezone.now(),
                expires_at=expires_at,
            )

            copy_note = f" (Book ID: {cp.copy_id})" if cp else ""

            portal_notif_title = f"Pre-booking ready: {book.title}"
            portal_notif_message = (
                f'"{book.title}"{copy_note} is available at '
                f'{lib.library_name}. Hold valid until '
                f'{expires_at.strftime("%d %b %Y")}.'
            )
            portal_notif_type = PortalNotification.TYPE_PREBOOKING_READY

            admin_message = (
                f"{member.full_name} ({member.get_role_display()} · "
                f"{member.member_id}) pre-booked "
                f'"{book.title}"{copy_note} — Ready for Pickup until '
                f'{expires_at.strftime("%d %b %Y")}.'
            )

        else:
            cp = assign_copy_for_prebooking(
                lib, book, prefer_available=False
            )

            pb = BookPreBooking.objects.create(
                library=lib,
                book=book,
                book_copy=cp,
                member=member,
                status=BookPreBooking.STATUS_PENDING,
            )

            copy_note = f" (Book ID: {cp.copy_id})" if cp else ""

            portal_notif_title = f"Pre-booking queued: {book.title}"
            portal_notif_message = (
                f'You will be notified in-app and by email when '
                f'"{book.title}"{copy_note} is returned at '
                f'{lib.library_name}.'
            )
            portal_notif_type = PortalNotification.TYPE_PREBOOKING_CONFIRMED

            admin_message = (
                f"{member.full_name} ({member.get_role_display()} · "
                f"{member.member_id}) placed a pre-booking request for "
                f'"{book.title}"{copy_note} (Waiting in Queue).'
            )

        # Select the correct portal page for this member.
        if member.role == "student":
            portal_path = reverse("portal:student_prebookings")
        elif member.role == "teacher":
            portal_path = reverse("portal:teacher_prebookings")
        else:
            portal_path = reverse("portal:member_prebookings")

        # Notify the member.
        create_portal_notification(
            library=lib,
            member=member,
            title=portal_notif_title,
            message=portal_notif_message,
            notif_type=portal_notif_type,
            related_book=book,
            link_url=portal_path,
        )

        # Notify the library administrator.
        from dashboards.models import LibraryNotification
        from dashboards.services import create_library_notification

        create_library_notification(
            library=lib,
            title=f"New Pre-Booking ({member.get_role_display()}): {book.title}",
            message=admin_message,
            notif_type=LibraryNotification.TYPE_PREBOOKING,
            member=member,
            book=book,
            book_copy=cp,
            prebooking=pb,
            link_url=reverse("dashboard:notifications"),
        )

        # Publish only after the booking and notifications are created.
        publish_live_update(
            lib.pk,
            "prebookings",
            "created",
            member_id=member.pk,
        )

        return Response(
            BookPreBookingSerializer(pb).data,
            status=status.HTTP_201_CREATED,
        )
    @action(detail=True, methods=["get", "post"])
    def reviews(self, request, pk=None):
        member = request.user.member_profile
        lib = member.owner.library
        book = self.get_object()
        if request.method == "POST":
            rating = max(1, min(5, int(request.data.get("rating") or 5)))
            text = (request.data.get("review_text") or "").strip()[:1000]
            rev, _ = BookReview.objects.update_or_create(
                book=book, member=member,
                defaults={"library": lib, "rating": rating, "review_text": text},
            )
            return Response(BookReviewSerializer(rev).data, status=status.HTTP_201_CREATED)
        qs = BookReview.objects.filter(library=lib, book=book).select_related("member", "book")
        return Response(BookReviewSerializer(qs, many=True).data)


class PortalLoanViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = TransactionSerializer
    permission_classes = [IsPortalMember]

    def get_queryset(self):
        member = self.request.user.member_profile
        lib = member.owner.library
        return (
            Transaction.objects.for_library(lib)
            .filter(member=member)
            .select_related("member", "book", "book_copy")
            .order_by("-issue_date", "-created_at")
        )


class PortalPreBookingViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = BookPreBookingSerializer
    permission_classes = [IsPortalMember]

    def get_queryset(self):
        member = self.request.user.member_profile
        return (
            BookPreBooking.objects.filter(library=member.owner.library, member=member)
            .select_related("book", "book_copy")
            .order_by("-created_at")
        )

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        pb = self.get_object()
        if pb.status in (BookPreBooking.STATUS_PENDING, BookPreBooking.STATUS_READY):
            pb.status = BookPreBooking.STATUS_CANCELLED
            pb.save(update_fields=["status", "updated_at"])

            from dashboards.models import LibraryNotification
            from dashboards.services import create_library_notification

            create_library_notification(
                library=pb.library,
                title=f"Pre-Booking Cancelled: {pb.book.title}",
                message=(
                    f"{pb.member.full_name} ({pb.member.member_id}) "
                    f'cancelled their pre-booking for "{pb.book.title}".'
                ),
                notif_type=LibraryNotification.TYPE_PREBOOKING_CANCELLED,
                member=pb.member,
                book=pb.book,
                prebooking=pb,
                link_url=reverse("dashboard:notifications"),
            )

            publish_live_update(
                pb.library_id,
                "prebookings",
                "status_changed",
                member_id=pb.member_id,
            )
        return Response(self.get_serializer(pb).data)


class PortalClearanceViewSet(viewsets.ModelViewSet):
    serializer_class = ClearanceRequestSerializer
    permission_classes = [IsPortalMember]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        member = self.request.user.member_profile
        return ClearanceRequest.objects.filter(library=member.owner.library, member=member)

    def perform_create(self, serializer):
        member = self.request.user.member_profile
        serializer.save(library=member.owner.library, member=member)

    @action(detail=False, methods=["get"])
    def status_summary(self, request):
        member = request.user.member_profile
        return Response({
            "clearance_status": member.clearance_status,
            "clearance_date": member.clearance_date,
            "blocking": _build_blocking_reasons(member, member.owner),
        })


class PortalBookAcquisitionRequestViewSet(viewsets.ModelViewSet):
    serializer_class = BookAcquisitionRequestSerializer
    permission_classes = [IsPortalMember]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        member = self.request.user.member_profile
        return BookAcquisitionRequest.objects.filter(library=member.owner.library, member=member)

    def perform_create(self, serializer):
        member = self.request.user.member_profile
        serializer.save(library=member.owner.library, member=member)


class PortalFineSummaryAPIView(APIView):
    permission_classes = [IsPortalMember]

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def get(self, request):
        member = request.user.member_profile
        lib = member.owner.library
        unpaid = Fine.objects.for_library(lib).filter(transaction__member=member, status=Fine.STATUS_UNPAID).select_related("transaction")
        from subscriptions.features import library_has_feature
        role_prefix = "member" if member.role == "general" else "student"
        history_enabled = library_has_feature(lib, f"{role_prefix}_payment_history")
        payments = Payment.objects.filter(library=lib, fine__transaction__member=member, status=Payment.STATUS_SUCCESS).select_related("fine") if history_enabled else Payment.objects.none()
        total_due = unpaid.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")
        return Response({
            "total_due": str(total_due),
            "unpaid_fines": FineSerializer(unpaid, many=True).data,
            "payments": PaymentSerializer(payments, many=True).data,
            "payment_history_enabled": history_enabled,
        })


class PortalClassroomViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ClassroomSerializer
    permission_classes = [IsPortalMember]

    def get_queryset(self):
        member = self.request.user.member_profile
        lib = member.owner.library
        if member.role == "teacher":
            return Classroom.objects.filter(library=lib, teacher=member).select_related("teacher")
        return Classroom.objects.filter(library=lib, enrollments__student=member).select_related("teacher")

    @action(detail=True, methods=["get"])
    def materials(self, request, pk=None):
        cls_obj = self.get_object()
        qs = StudyMaterial.objects.filter(classroom=cls_obj)
        return Response(StudyMaterialSerializer(qs, many=True).data)


class PortalNotificationViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = PortalNotificationSerializer
    permission_classes = [IsPortalMember]

    def get_queryset(self):
        member = self.request.user.member_profile
        return PortalNotification.objects.filter(library=member.owner.library, member=member)

    @action(detail=True, methods=["post"])
    def read(self, request, pk=None):
        notif = self.get_object()
        if not notif.is_read:
            notif.is_read = True
            notif.save(update_fields=["is_read"])
        return Response(self.get_serializer(notif).data)
