"""
api/views.py
────────────
High-performance DRF ViewSets & APIViews for Library Admin, Auth, Reports,
Subscriptions, and Google Drive Backup.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.db import transaction as db_tx
from django.db.models import Avg, Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema

from accounts.models import Library, LibraryRuleSettings
from books.models import Book, BookCopy, Category, StockAudit, StockAuditItem
from books.services import create_book_copies, derive_library_code
from core.gdrive_backup import (
    get_target_drive_folder_name,
    oauth_is_configured,
    sync_user_backup_to_drive,
)
from core.models import GoogleDriveBackupConnection, OTPVerification
from core.otp_service import (
    check_otp_send_rate_limit,
    check_otp_verify_rate_limit,
    issue_otp,
    mask_email,
    resolve_library_account,
    verify_otp,
)
from core.security import get_client_ip
from core.realtime import publish_live_update
from dashboards.models import LibraryNotification
from finance.models import BookPurchase, Expense, Fine, Payment, Vendor, generate_receipt_number
from members.clearance_certificate import build_clearance_pdf, compute_clearance_signature
from members.id_card import build_member_id_card_pdf, build_member_card_verify_url
from members.models import AcademicYear, Course, Department, Member, Semester
from members.views import _build_blocking_reasons, _resolve_clearance_requests
from portal.models import BookAcquisitionRequest, ClearanceRequest, PortalNotification
from portal.services import create_portal_notification, fulfill_prebooking_on_issue, notify_next_prebooking_for_book, sync_member_portal_status
from subscriptions.features import check_library_quota, get_active_plan, portal_capabilities_for_library
from subscriptions.models import Plan, Subscription
from transactions.models import MissingBook, Transaction, compute_due_schedule

from .permissions import IsLibraryAdmin, IsLibraryAdminOrPortalMember
from .serializers import (
    AcademicYearSerializer,
    BookAcquisitionRequestSerializer,
    BookCopySerializer,
    BookPurchaseSerializer,
    BookSerializer,
    CategorySerializer,
    ClearanceRequestSerializer,
    CourseSerializer,
    DepartmentSerializer,
    ExpenseSerializer,
    FineSerializer,
    GoogleDriveBackupConnectionSerializer,
    LibraryNotificationSerializer,
    LibraryRuleSettingsSerializer,
    LibrarySerializer,
    MemberSerializer,
    MissingBookSerializer,
    PaymentSerializer,
    PlanSerializer,
    SemesterSerializer,
    StockAuditItemSerializer,
    StockAuditSerializer,
    SubscriptionSerializer,
    TransactionSerializer,
    VendorSerializer,
)


# ─────────────────────────────────────────────────────────────────────────────
# Auth & Current User Profile (JWT + Passwordless OTP)
# ─────────────────────────────────────────────────────────────────────────────

class OTPRequestAPIView(APIView):
    """POST { identifier } -> issues Email OTP for Library Admin or Portal Member login."""
    permission_classes = [permissions.AllowAny]

    @extend_schema(request=OpenApiTypes.OBJECT, responses=OpenApiTypes.OBJECT)
    def post(self, request):
        identifier = (request.data.get("identifier") or "").strip()
        if not identifier:
            return Response({"detail": "Identifier (User ID or Email) is required."}, status=status.HTTP_400_BAD_REQUEST)

        client_ip = get_client_ip(request)
        user, _lib, email = resolve_library_account(identifier, admin_only=False)
        if not user or not email:
            return Response({"detail": "No active account found for this identifier."}, status=status.HTTP_404_NOT_FOUND)

        if hasattr(user, "member_profile"):
            m = user.member_profile
            if m.status != "active":
                return Response({"detail": "Portal account is inactive."}, status=status.HTTP_403_FORBIDDEN)
            scope = OTPVerification.SCOPE_PORTAL
            ident = f"api_portal:{m.pk}"
            role = m.role
            ctx = "Portal API Sign In"
        elif hasattr(user, "library"):
            scope = OTPVerification.SCOPE_LIBRARY
            ident = f"api_lib:{user.pk}"
            role = "library_admin"
            ctx = "API Sign In"
        else:
            return Response({"detail": "Account not eligible for library/portal OTP API."}, status=status.HTTP_403_FORBIDDEN)

        ok_rl, err_rl = check_otp_send_rate_limit(scope=scope, identifier=ident, ip_address=client_ip)
        if not ok_rl:
            return Response({"detail": err_rl}, status=status.HTTP_429_TOO_MANY_REQUESTS)

        rec, _ = issue_otp(
            scope=scope,
            purpose=OTPVerification.PURPOSE_LOGIN,
            identifier=ident,
            recipient_email=email,
            user=user,
            context_label=ctx,
        )
        if rec is None:
            return Response({"detail": "Could not deliver OTP email."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response({"sent": True, "role": role, "masked_email": mask_email(email)})


class OTPVerifyAPIView(APIView):
    """POST { identifier, otp_code } -> verifies Email OTP and returns JWT access + refresh tokens."""
    permission_classes = [permissions.AllowAny]

    @extend_schema(request=OpenApiTypes.OBJECT, responses=OpenApiTypes.OBJECT)
    def post(self, request):
        identifier = (request.data.get("identifier") or "").strip()
        otp_code = (request.data.get("otp_code") or "").strip()
        if not identifier or not otp_code:
            return Response({"detail": "identifier and otp_code are required."}, status=status.HTTP_400_BAD_REQUEST)

        client_ip = get_client_ip(request)
        user, _lib, _email = resolve_library_account(identifier, admin_only=False)
        if not user:
            return Response({"detail": "Account not found."}, status=status.HTTP_404_NOT_FOUND)

        if hasattr(user, "member_profile"):
            m = user.member_profile
            if m.status != "active":
                return Response({"detail": "Portal account is inactive."}, status=status.HTTP_403_FORBIDDEN)
            scope = OTPVerification.SCOPE_PORTAL
            ident = f"api_portal:{m.pk}"
        elif hasattr(user, "library"):
            scope = OTPVerification.SCOPE_LIBRARY
            ident = f"api_lib:{user.pk}"
        else:
            return Response({"detail": "Account not eligible."}, status=status.HTTP_403_FORBIDDEN)

        ok_rl, err_rl = check_otp_verify_rate_limit(ip_address=client_ip)
        if not ok_rl:
            return Response({"detail": err_rl}, status=status.HTTP_429_TOO_MANY_REQUESTS)

        ok, _otp_record, msg = verify_otp(
            scope=scope,
            purpose=OTPVerification.PURPOSE_LOGIN,
            identifier=ident,
            code=otp_code,
            expected_user=user,
        )
        if not ok:
            return Response({"detail": msg}, status=status.HTTP_400_BAD_REQUEST)

        refresh = RefreshToken.for_user(user)
        return Response({
            "access": str(refresh.access_token),
            "refresh": str(refresh),
            "username": user.username,
        })


class MeAPIView(APIView):
    """GET current authenticated user profile, library/portal context, and capabilities."""
    permission_classes = [permissions.IsAuthenticated]

    def _serialize_caps(self, lib):
        caps = dict(portal_capabilities_for_library(lib))
        if caps.get("plan") is not None:
            caps["plan"] = PlanSerializer(caps["plan"]).data
        return caps

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def get(self, request):
        user = request.user
        data = {
            "id": user.pk,
            "username": user.username,
            "email": user.email,
            "full_name": user.get_full_name() or user.username,
        }
        if hasattr(user, "library"):
            lib = user.library
            data["role"] = "library_admin"
            data["library"] = LibrarySerializer(lib).data
            data["rules"] = LibraryRuleSettingsSerializer(lib.rules).data
            data["capabilities"] = self._serialize_caps(lib)
        elif hasattr(user, "member_profile"):
            m = user.member_profile
            lib = m.owner.library
            data["role"] = m.role
            data["member"] = MemberSerializer(m).data
            data["library"] = LibrarySerializer(lib).data
            data["capabilities"] = self._serialize_caps(lib)
        elif user.is_superuser:
            data["role"] = "superuser"
        return Response(data)


# ─────────────────────────────────────────────────────────────────────────────
# Books, Copies, Categories, Stock Audits & Acquisition Requests
# ─────────────────────────────────────────────────────────────────────────────

class CategoryViewSet(viewsets.ModelViewSet):
    serializer_class = CategorySerializer
    permission_classes = [IsLibraryAdmin]
    search_fields = ["name"]

    def get_queryset(self):
        return Category.objects.filter(owner=self.request.user).order_by("name")

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)


class BookViewSet(viewsets.ModelViewSet):
    serializer_class = BookSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        qs = (
            Book.objects.filter(owner=self.request.user)
            .select_related("category")
            .annotate(
                ann_total_copies=Count("copies", distinct=True),
                ann_avail_copies=Count("copies", filter=Q(copies__status=BookCopy.Status.AVAILABLE), distinct=True),
                ann_borrowed_copies=Count("copies", filter=Q(copies__status=BookCopy.Status.BORROWED), distinct=True),
                avg_rating=Avg("reviews__rating"),
                review_count=Count("reviews", distinct=True),
            )
            .order_by("-created_at")
        )
        q = (self.request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(Q(title__icontains=q) | Q(author__icontains=q) | Q(isbn__icontains=q))
        cat = (self.request.query_params.get("category") or "").strip()
        if cat.isdigit():
            qs = qs.filter(category_id=int(cat))
        return qs

    def create(self, request, *args, **kwargs):
        lib = request.user.library
        copies_to_create = max(1, int(request.data.get("total_copies") or 1))
        ok_b, err_b = check_library_quota(lib, "books", 1)
        if not ok_b:
            return Response({"detail": err_b}, status=status.HTTP_403_FORBIDDEN)
        ok_c, err_c = check_library_quota(lib, "book_copies", copies_to_create)
        if not ok_c:
            return Response({"detail": err_c}, status=status.HTTP_403_FORBIDDEN)

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with db_tx.atomic():
            book = serializer.save(
                owner=request.user,
                total_copies=copies_to_create,
                available_copies=copies_to_create,
            )
            create_book_copies(book, derive_library_code(lib), copies_to_create)
        return Response(self.get_serializer(book).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"])
    def copies(self, request, pk=None):
        book = self.get_object()
        qs = book.copies.select_related("book").order_by("copy_number", "copy_id")
        return Response(BookCopySerializer(qs, many=True).data)


class BookCopyViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = BookCopySerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        qs = BookCopy.objects.filter(book__owner=self.request.user).select_related("book").order_by("copy_id")
        q = (self.request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(Q(copy_id__icontains=q) | Q(book__title__icontains=q) | Q(book__isbn__icontains=q))
        st = (self.request.query_params.get("status") or "").strip()
        if st:
            qs = qs.filter(status=st)
        return qs


class StockAuditViewSet(viewsets.ModelViewSet):
    serializer_class = StockAuditSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        return StockAudit.objects.filter(owner=self.request.user).select_related("category")

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        shelf = (serializer.validated_data.get("shelf_filter") or "").strip()
        cat = serializer.validated_data.get("category")

        copies_qs = BookCopy.objects.filter(book__owner=request.user).select_related("book")
        if shelf:
            copies_qs = copies_qs.filter(book__shelf_location__icontains=shelf)
        if cat:
            copies_qs = copies_qs.filter(book__category=cat)
        copies = list(copies_qs)
        if not copies:
            return Response({"detail": "No physical copies match this audit scope."}, status=status.HTTP_400_BAD_REQUEST)

        with db_tx.atomic():
            audit = serializer.save(owner=request.user)
            StockAuditItem.objects.bulk_create([
                StockAuditItem(
                    audit=audit,
                    book_copy=cp,
                    expected_status=cp.status,
                    verified=(cp.status == BookCopy.Status.BORROWED),
                    finding=StockAuditItem.FINDING_BORROWED_OK if cp.status == BookCopy.Status.BORROWED else StockAuditItem.FINDING_PENDING,
                )
                for cp in copies
            ])
        return Response(self.get_serializer(audit).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"])
    def items(self, request, pk=None):
        audit = self.get_object()
        qs = audit.items.select_related("book_copy", "book_copy__book")
        page = self.paginate_queryset(qs)
        if page is not None:
            return self.get_paginated_response(StockAuditItemSerializer(page, many=True).data)
        return Response(StockAuditItemSerializer(qs, many=True).data)

    @action(detail=True, methods=["post"])
    def scan(self, request, pk=None):
        audit = self.get_object()
        if audit.status == StockAudit.STATUS_COMPLETED:
            return Response({"detail": "Audit is already completed."}, status=status.HTTP_400_BAD_REQUEST)
        copy_id = (request.data.get("copy_id") or "").strip()
        finding = (request.data.get("finding") or StockAuditItem.FINDING_PRESENT).strip()
        if finding not in (StockAuditItem.FINDING_PRESENT, StockAuditItem.FINDING_DAMAGED, StockAuditItem.FINDING_MISSING):
            finding = StockAuditItem.FINDING_PRESENT

        item = audit.items.select_related("book_copy", "book_copy__book").filter(book_copy__copy_id__iexact=copy_id).first()
        if not item:
            return Response({"detail": f"Copy '{copy_id}' not in this audit scope."}, status=status.HTTP_404_NOT_FOUND)
        item.verified = finding != StockAuditItem.FINDING_MISSING
        item.verified_at = timezone.now()
        item.finding = finding
        item.save(update_fields=["verified", "verified_at", "finding"])
        return Response(StockAuditItemSerializer(item).data)

    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        audit = self.get_object()
        if audit.status != StockAudit.STATUS_COMPLETED:
            with db_tx.atomic():
                audit.items.filter(finding=StockAuditItem.FINDING_PENDING).update(
                    finding=StockAuditItem.FINDING_MISSING, verified=False
                )
                audit.status = StockAudit.STATUS_COMPLETED
                audit.completed_at = timezone.now()
                audit.save(update_fields=["status", "completed_at"])
        return Response(self.get_serializer(audit).data)


class AdminBookAcquisitionRequestViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = BookAcquisitionRequestSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        return BookAcquisitionRequest.objects.filter(library=self.request.user.library).select_related("member")

    @action(detail=True, methods=["post"], url_path="update-status")
    def update_status(self, request, pk=None):
        obj = self.get_object()
        new_status = (request.data.get("status") or "").strip()
        admin_note = (request.data.get("admin_note") or "").strip()[:500]
        if new_status not in {c[0] for c in BookAcquisitionRequest.STATUS_CHOICES}:
            return Response({"detail": "Invalid status."}, status=status.HTTP_400_BAD_REQUEST)
        obj.status = new_status
        obj.admin_note = admin_note
        obj.save(update_fields=["status", "admin_note", "updated_at"])
        create_portal_notification(
            library=self.request.user.library,
            member=obj.member,
            title=f"Book Request Updated: {obj.title}",
            message=f'Your request for "{obj.title}" is now {obj.get_status_display()}.',
            link_url="/portal/book-requests/",
        )
        return Response(self.get_serializer(obj).data)


# ─────────────────────────────────────────────────────────────────────────────
# Members & Academic Lookups
# ─────────────────────────────────────────────────────────────────────────────

class DepartmentViewSet(viewsets.ModelViewSet):
    serializer_class = DepartmentSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        return Department.objects.filter(owner=self.request.user).order_by("name")

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)


class CourseViewSet(viewsets.ModelViewSet):
    serializer_class = CourseSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        return Course.objects.filter(owner=self.request.user).order_by("name")

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)


class AcademicYearViewSet(viewsets.ModelViewSet):
    serializer_class = AcademicYearSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        return AcademicYear.objects.filter(owner=self.request.user).order_by("order", "name")

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)


class SemesterViewSet(viewsets.ModelViewSet):
    serializer_class = SemesterSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        return Semester.objects.filter(owner=self.request.user).order_by("order", "name")

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)


class MemberViewSet(viewsets.ModelViewSet):
    serializer_class = MemberSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        qs = (
            Member.objects.filter(owner=self.request.user)
            .select_related("department", "course", "year", "semester", "user")
            .order_by("-date_joined")
        )
        q = (self.request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(first_name__icontains=q) | Q(last_name__icontains=q)
                | Q(member_id__icontains=q) | Q(email__icontains=q) | Q(phone__icontains=q)
            )
        for param, field in (("role", "role"), ("status", "status"), ("clearance_status", "clearance_status")):
            val = (self.request.query_params.get(param) or "").strip()
            if val:
                qs = qs.filter(**{field: val})
        return qs

    def create(self, request, *args, **kwargs):
        lib = request.user.library
        ok_m, err_m = check_library_quota(lib, "members", 1)
        if not ok_m:
            return Response({"detail": err_m}, status=status.HTTP_403_FORBIDDEN)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        req_role = serializer.validated_data.get("role")
        if req_role not in lib.allowed_role_codes:
            from rest_framework.exceptions import ValidationError
            allowed_disp = ", ".join(label for _, label in lib.allowed_member_roles)
            raise ValidationError({"role": f"Allowed role(s) for this library type: {allowed_disp}."})

        if (
            req_role == "general"
            and serializer.validated_data.get("status", "active") != "active"
        ):
            from rest_framework.exceptions import ValidationError
            raise ValidationError("New General Members must start with Active status.")

        try:
            from subscriptions.features import member_capacity_lock
            with member_capacity_lock(lib, 1):
                member = serializer.save(owner=request.user)
        except ValueError as exc:
            from rest_framework.exceptions import ValidationError
            raise ValidationError({"detail": str(exc)}) from exc
        if member.status == "active":
            from members.onboarding_service import deliver_member_onboarding_email
            deliver_member_onboarding_email(
                member,
                library=lib,
                request=request,
                synchronous=True,
            )
        return Response(self.get_serializer(member).data, status=status.HTTP_201_CREATED)

    def perform_update(self, serializer):
        instance = serializer.instance
        lib = getattr(self.request.user, "library", None)
        new_role = serializer.validated_data.get("role", instance.role)
        if lib is not None and new_role not in lib.allowed_role_codes:
            from rest_framework.exceptions import ValidationError
            allowed_disp = ", ".join(label for _, label in lib.allowed_member_roles)
            raise ValidationError({"role": f"Allowed role(s) for this library type: {allowed_disp}."})
        new_status = serializer.validated_data.get("status", instance.status)
        new_reason = serializer.validated_data.get("inactive_reason_type", instance.inactive_reason_type)

        if instance.role == "general" and new_status != instance.status:
            from rest_framework.exceptions import ValidationError
            raise ValidationError(
                "General Member status is managed through clearance and membership renewal."
            )

        if instance.role == "teacher" and (
            (new_status == "retired" and instance.status != "retired")
            or (new_status == "inactive" and new_reason == Member.INACTIVE_REASON_TRANSFERRED)
        ):
            blocking = _build_blocking_reasons(instance, self.request.user)
            if blocking["has_blocking"] or instance.clearance_status != "cleared":
                from rest_framework.exceptions import ValidationError
                raise ValidationError("Library clearance certificate is required before retiring or transferring a teacher.")
        try:
            if instance.status != "active" and new_status == "active":
                from subscriptions.features import member_capacity_lock
                with member_capacity_lock(getattr(self.request.user, "library", None), 1):
                    member = serializer.save()
            else:
                member = serializer.save()
        except ValueError as exc:
            from rest_framework.exceptions import ValidationError
            raise ValidationError({"detail": str(exc)}) from exc
        sync_member_portal_status(member)

    @action(detail=True, methods=["get"], url_path="clearance-status")
    def clearance_status_check(self, request, pk=None):
        member = self.get_object()
        blocking = _build_blocking_reasons(member, request.user)
        return Response({
            "member_id": member.member_id,
            "clearance_status": member.clearance_status,
            "blocking": blocking,
        })

    @action(detail=True, methods=["post"], url_path="issue-clearance")
    def issue_clearance(self, request, pk=None):
        member = self.get_object()
        blocking = _build_blocking_reasons(member, request.user)
        if blocking["has_blocking"]:
            return Response({"detail": "Outstanding library obligations must be cleared first.", "blocking": blocking}, status=status.HTTP_400_BAD_REQUEST)

        target_status = (request.data.get("target_status") or "").strip().lower()
        if member.clearance_status != "cleared":
            member.clearance_status = "cleared"
            member.clearance_date = timezone.now()
            member.cleared_by = request.user
        if member.role == "teacher":
            if target_status == "retired":
                member.status = "retired"
            elif target_status == "transferred":
                member.status = "inactive"
                member.inactive_reason_type = Member.INACTIVE_REASON_TRANSFERRED
                member.inactive_reason = "Transferred"
        elif member.role == "student" and target_status == "passout":
            member.status = "passout"
        elif member.role == "general":
            member.status = "membership_closed"

        member.save()
        _resolve_clearance_requests(member, request.user)
        sync_member_portal_status(member)
        return Response(MemberSerializer(member).data)

    @action(detail=True, methods=["get"], url_path="id-card")
    def id_card(self, request, pk=None):
        member = self.get_object()
        verify_url = build_member_card_verify_url(member, request=request)
        pdf_bytes, filename = build_member_id_card_pdf(member, library=request.user.library, verify_url=verify_url)
        resp = HttpResponse(pdf_bytes, content_type="application/pdf")
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp

    @action(detail=True, methods=["get"], url_path="clearance-certificate")
    def clearance_certificate_pdf(self, request, pk=None):
        member = self.get_object()
        if member.clearance_status != "cleared":
            return Response({"detail": "Member is not cleared yet."}, status=status.HTTP_400_BAD_REQUEST)
        sig = compute_clearance_signature(member)
        verify_url = request.build_absolute_uri(reverse("members:verify_clearance", args=[member.pk, sig]))
        pdf_bytes, filename = build_clearance_pdf(member, library=request.user.library, verify_url=verify_url)
        resp = HttpResponse(pdf_bytes, content_type="application/pdf")
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp


class AdminClearanceRequestViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ClearanceRequestSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        return ClearanceRequest.objects.filter(library=self.request.user.library).select_related("member")


# ─────────────────────────────────────────────────────────────────────────────
# Transactions & Missing Books
# ─────────────────────────────────────────────────────────────────────────────

class TransactionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = TransactionSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        qs = (
            Transaction.objects.for_library(self.request.user.library)
            .select_related("member", "book", "book_copy")
            .order_by("-created_at")
        )
        st = (self.request.query_params.get("status") or "").strip()
        if st:
            qs = qs.filter(status=st)
        q = (self.request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(transaction_id__icontains=q) | Q(member__member_id__icontains=q)
                | Q(member__first_name__icontains=q) | Q(book__title__icontains=q)
                | Q(book_copy__copy_id__icontains=q)
            )
        return qs

    @action(detail=False, methods=["post"])
    def issue(self, request):
        lib = request.user.library
        member_id = (request.data.get("member_id") or "").strip()
        copy_id = (request.data.get("copy_id") or "").strip()
        notes = (request.data.get("notes") or "").strip()

        member = get_object_or_404(Member, owner=request.user, member_id__iexact=member_id)
        if member.status != "active":
            return Response({"detail": f"Member is {member.status} and cannot borrow."}, status=status.HTTP_400_BAD_REQUEST)
        if member.is_membership_expired:
            return Response({"detail": "Member's library membership has expired. Renew membership first."}, status=status.HTTP_400_BAD_REQUEST)

        copy = get_object_or_404(BookCopy.objects.select_related("book"), book__owner=request.user, copy_id__iexact=copy_id)
        if copy.status != BookCopy.Status.AVAILABLE:
            return Response({"detail": f"Copy {copy.copy_id} is currently {copy.status}."}, status=status.HTTP_400_BAD_REQUEST)

        rules = getattr(lib, "rules", None)
        loan_days = Decimal(str(getattr(rules, "borrowing_period", None) or "14"))
        fine_rate = Decimal(getattr(rules, "late_fine", Decimal("2.00")) or Decimal("2.00"))
        due_date, due_at = compute_due_schedule(date.today(), loan_days, library=lib)

        with db_tx.atomic():
            locked = BookCopy.objects.select_for_update().get(pk=copy.pk)
            if locked.status != BookCopy.Status.AVAILABLE:
                return Response({"detail": "Copy is no longer available."}, status=status.HTTP_409_CONFLICT)
            txn = Transaction.objects.create(
                library=lib,
                member=member,
                book=locked.book,
                book_copy=locked,
                issue_date=date.today(),
                due_date=due_date,
                due_at=due_at,
                loan_duration_days=loan_days,
                fine_rate_per_day=fine_rate,
                status=Transaction.STATUS_ISSUED,
                issued_by=request.user.get_full_name() or request.user.username,
                notes=notes,
            )
            locked.borrow()
        fulfill_prebooking_on_issue(lib, locked.book, member, book_copy=locked)

        publish_live_update(
            lib.pk,
            "transactions",
            "created",
            member_id=member.pk,
        )

        create_portal_notification(
            library=lib,
            member=member,
            title=f"Book issued: {locked.book.title}",
            message=(
                f'"{locked.book.title}" has been issued to you. '
                f"Please return it by {due_date.strftime('%d %b %Y')}."
            ),
            notif_type=PortalNotification.TYPE_GENERAL,
            related_book=locked.book,
            link_url=(
                reverse("portal:student_loans")
                if member.role == "student"
                else reverse("portal:teacher_loans")
                if member.role == "teacher"
                else reverse("portal:member_loans")
            ),
        )

        return Response(TransactionSerializer(txn).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="return-book")
    def return_book(self, request, pk=None):
        lib = request.user.library
        txn = self.get_object()
        if txn.status in (Transaction.STATUS_RETURNED, Transaction.STATUS_LOST):
            return Response({"detail": f"Transaction is already {txn.status}."}, status=status.HTTP_400_BAD_REQUEST)

        condition = (request.data.get("condition") or Transaction.CONDITION_GOOD).strip()
        damage_charge = Decimal(str(request.data.get("damage_charge") or "0.00"))
        return_notes = (request.data.get("return_notes") or "").strip()
        rdate = date.today()

        rules = getattr(lib, "rules", None)
        grace = int(getattr(rules, "grace_period", 0) or 0)
        overdue_days = max(0, txn.compute_overdue_days(reference_date=rdate, reference_dt=timezone.now()) - grace)
        overdue_fine = Decimal(overdue_days) * txn._live_fine_rate() if overdue_days > 0 else Decimal("0.00")

        with db_tx.atomic():
            txn.status = Transaction.STATUS_RETURNED
            txn.return_date = rdate
            txn.return_condition = condition if condition in (Transaction.CONDITION_GOOD, Transaction.CONDITION_FAIR, Transaction.CONDITION_DAMAGED) else Transaction.CONDITION_GOOD
            txn.damage_charge = damage_charge
            txn.return_notes = return_notes
            txn.returned_to = request.user.get_full_name() or request.user.username
            txn.save()

            if txn.book_copy_id:
                cp = txn.book_copy
                if condition == Transaction.CONDITION_DAMAGED:
                    cp.status = BookCopy.Status.DAMAGED
                    cp.returned_at = timezone.now()
                    cp.save(update_fields=["status", "returned_at", "updated_at"])
                elif cp.status == BookCopy.Status.BORROWED:
                    cp.return_copy()

            if overdue_fine > Decimal("0.00"):
                Fine.objects.update_or_create(
                    library=lib, transaction=txn, fine_type=Fine.TYPE_OVERDUE,
                    defaults={"amount": overdue_fine, "status": Fine.STATUS_UNPAID},
                )
            if condition == Transaction.CONDITION_DAMAGED and damage_charge > Decimal("0.00"):
                Fine.objects.update_or_create(
                    library=lib, transaction=txn, fine_type=Fine.TYPE_DAMAGE,
                    defaults={"amount": damage_charge, "status": Fine.STATUS_UNPAID},
                )

        publish_live_update(
            lib.pk,
            "transactions",
            "updated",
            member_id=txn.member_id,
        )

        create_portal_notification(
            library=lib,
            member=txn.member,
            title=f"Book returned: {txn.book.title}",
            message=(
                f'Your book "{txn.book.title}" has been recorded as returned'
                + (
                    " in damaged condition."
                    if condition == Transaction.CONDITION_DAMAGED
                    else "."
                )
            ),
            notif_type=PortalNotification.TYPE_GENERAL,
            related_book=txn.book,
            link_url=(
                reverse("portal:student_loans")
                if txn.member.role == "student"
                else reverse("portal:teacher_loans")
                if txn.member.role == "teacher"
                else reverse("portal:member_loans")
            ),
        )

        if condition != Transaction.CONDITION_DAMAGED and txn.book_copy_id:
            notify_next_prebooking_for_book(lib, txn.book, returned_copy=txn.book_copy)

        return Response(TransactionSerializer(txn).data)

    @action(detail=True, methods=["post"])
    def renew(self, request, pk=None):
        lib = request.user.library
        txn = self.get_object()
        if txn.status not in (Transaction.STATUS_ISSUED, Transaction.STATUS_OVERDUE_SETTLED):
            return Response({"detail": "Only active non-overdue loans can be renewed."}, status=status.HTTP_400_BAD_REQUEST)
        rules = getattr(lib, "rules", None)
        max_renewals = int(getattr(rules, "max_renewal_count", 2) or 2)
        if txn.renewal_count >= max_renewals:
            return Response({"detail": f"Maximum renewals ({max_renewals}) reached."}, status=status.HTTP_400_BAD_REQUEST)
        if Fine.objects.for_library(lib).filter(transaction=txn, status=Fine.STATUS_UNPAID).exists():
            return Response({"detail": "Clear unpaid fines on this loan before renewing."}, status=status.HTTP_400_BAD_REQUEST)

        extra_days = Decimal(str(getattr(rules, "borrowing_period", None) or "14"))
        base_d = max(txn.due_date, date.today())
        new_due_date, new_due_at = compute_due_schedule(base_d, extra_days, library=lib)
        txn.due_date = new_due_date
        txn.due_at = new_due_at
        txn.renewal_count += 1
        txn.save(update_fields=["due_date", "due_at", "renewal_count", "updated_at"])

        publish_live_update(
            lib.pk,
            "transactions",
            "updated",
            member_id=txn.member_id,
        )

        create_portal_notification(
            library=lib,
            member=txn.member,
            title=f"Loan renewed: {txn.book.title}",
            message=(
                f'Your loan for "{txn.book.title}" has been renewed. '
                f"Your new due date is {new_due_date.strftime('%d %b %Y')}."
            ),
            notif_type=PortalNotification.TYPE_GENERAL,
            related_book=txn.book,
            link_url=(
                reverse("portal:student_loans")
                if txn.member.role == "student"
                else reverse("portal:teacher_loans")
                if txn.member.role == "teacher"
                else reverse("portal:member_loans")
            ),
        )

        return Response(TransactionSerializer(txn).data)

    @action(detail=False, methods=["get"], url_path="scan-lookup")
    def scan_lookup(self, request):
        code = (request.query_params.get("code") or "").strip()
        if not code:
            return Response({"detail": "code query parameter is required."}, status=status.HTTP_400_BAD_REQUEST)
        txn = (
            Transaction.objects.for_library(request.user.library)
            .select_related("member", "book", "book_copy")
            .filter(Q(book_copy__copy_id__iexact=code) | Q(transaction_id__iexact=code))
            .order_by("-created_at")
            .first()
        )
        if not txn:
            return Response({"found": False}, status=status.HTTP_404_NOT_FOUND)
        return Response({"found": True, "transaction": TransactionSerializer(txn).data})


class MissingBookViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = MissingBookSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        return MissingBook.objects.for_library(self.request.user.library).select_related("transaction__member", "book")


# ─────────────────────────────────────────────────────────────────────────────
# Finance ViewSets
# ─────────────────────────────────────────────────────────────────────────────

class FineViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = FineSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        qs = Fine.objects.for_library(self.request.user.library).select_related("transaction")
        st = (self.request.query_params.get("status") or "").strip()
        if st:
            qs = qs.filter(status=st)
        return qs

    @action(detail=True, methods=["post"], url_path="collect-cash")
    def collect_cash(self, request, pk=None):
        lib = request.user.library
        fine = self.get_object()
        if fine.status != Fine.STATUS_UNPAID:
            return Response({"detail": "Fine is already settled."}, status=status.HTTP_400_BAD_REQUEST)
        method = (request.data.get("method") or Payment.METHOD_CASH).strip()
        with db_tx.atomic():
            payment = Payment.objects.create(
                library=lib,
                fine=fine,
                amount=fine.amount,
                method=method,
                status=Payment.STATUS_PENDING,
                receipt_number=generate_receipt_number(lib),
                collected_by=request.user.get_full_name() or request.user.username,
            )
            payment.mark_success()
        return Response(PaymentSerializer(payment).data)

    @action(detail=True, methods=["post"])
    def waive(self, request, pk=None):
        fine = self.get_object()
        if fine.status != Fine.STATUS_UNPAID:
            return Response({"detail": "Only unpaid fines can be waived."}, status=status.HTTP_400_BAD_REQUEST)
        fine.status = Fine.STATUS_WAIVED
        fine.paid_date = timezone.localdate()
        fine.payment_method = Fine.METHOD_WAIVER
        fine.save(update_fields=["status", "paid_date", "payment_method", "updated_at"])
        return Response(FineSerializer(fine).data)


class PaymentViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = PaymentSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        return Payment.objects.filter(library=self.request.user.library).select_related("fine").order_by("-transaction_date")


class ExpenseViewSet(viewsets.ModelViewSet):
    serializer_class = ExpenseSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        return Expense.objects.filter(library=self.request.user.library).order_by("-date", "-created_at")

    def perform_create(self, serializer):
        serializer.save(
            library=self.request.user.library,
            recorded_by=self.request.user.get_full_name() or self.request.user.username,
        )


class VendorViewSet(viewsets.ModelViewSet):
    serializer_class = VendorSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        return Vendor.objects.filter(library=self.request.user.library).order_by("name")

    def perform_create(self, serializer):
        serializer.save(library=self.request.user.library)


class BookPurchaseViewSet(viewsets.ModelViewSet):
    serializer_class = BookPurchaseSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        return BookPurchase.objects.filter(library=self.request.user.library).select_related("vendor", "book")

    def perform_create(self, serializer):
        lib = self.request.user.library
        with db_tx.atomic():
            purchase = serializer.save(library=lib)
            if purchase.payment_status == BookPurchase.STATUS_PAID:
                vlabel = f" ({purchase.vendor.name})" if purchase.vendor else ""
                exp = Expense.objects.create(
                    library=lib,
                    date=purchase.purchase_date,
                    description=f"Book Purchase: {purchase.title_snapshot} x{purchase.quantity}{vlabel}",
                    category=Expense.CATEGORY_BOOKS,
                    amount=purchase.total_amount,
                    recorded_by=self.request.user.get_full_name() or self.request.user.username,
                )
                purchase.expense = exp
                purchase.save(update_fields=["expense"])

    @action(detail=True, methods=["post"], url_path="mark-paid")
    def mark_paid(self, request, pk=None):
        lib = self.request.user.library
        purchase = self.get_object()
        if purchase.payment_status != BookPurchase.STATUS_PAID:
            with db_tx.atomic():
                exp = purchase.expense or Expense.objects.create(
                    library=lib,
                    date=timezone.localdate(),
                    description=f"Book Purchase: {purchase.title_snapshot} x{purchase.quantity}",
                    category=Expense.CATEGORY_BOOKS,
                    amount=purchase.total_amount,
                    recorded_by=request.user.get_full_name() or request.user.username,
                )
                purchase.payment_status = BookPurchase.STATUS_PAID
                purchase.expense = exp
                purchase.save(update_fields=["payment_status", "expense"])
        return Response(self.get_serializer(purchase).data)


# ─────────────────────────────────────────────────────────────────────────────
# Cached Dashboard Summary, Reports, Notifications, Subscriptions & Drive
# ─────────────────────────────────────────────────────────────────────────────

class DashboardSummaryAPIView(APIView):
    """Fast aggregated KPI endpoint for Library Admin (30s LocMemCache per library)."""
    permission_classes = [IsLibraryAdmin]

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def get(self, request):
        lib = request.user.library
        cache_key = f"api_dash_summary:{lib.pk}"
        cached = cache.get(cache_key)
        if cached and not request.query_params.get("fresh"):
            return Response(cached)

        today = timezone.localdate()
        payload = {
            "total_books": Book.objects.filter(owner=request.user).count(),
            "total_copies": BookCopy.objects.filter(book__owner=request.user).count(),
            "available_copies": BookCopy.objects.filter(book__owner=request.user, status=BookCopy.Status.AVAILABLE).count(),
            "total_members": Member.objects.filter(owner=request.user).count(),
            "active_members": Member.objects.filter(owner=request.user, status="active").count(),
            "active_loans": Transaction.objects.for_library(lib).filter(status__in=[Transaction.STATUS_ISSUED, Transaction.STATUS_OVERDUE]).count(),
            "overdue_loans": Transaction.objects.for_library(lib).filter(status=Transaction.STATUS_OVERDUE).count(),
            "unpaid_fines": f"{Decimal(Fine.objects.for_library(lib).filter(status=Fine.STATUS_UNPAID).aggregate(t=Sum('amount'))['t'] or 0):.2f}",
            "today_collection": f"{Decimal(Payment.objects.filter(library=lib, status=Payment.STATUS_SUCCESS, transaction_date__date=today).aggregate(t=Sum('amount'))['t'] or 0):.2f}",
            "unread_notifications": LibraryNotification.objects.filter(library=lib, is_read=False).count(),
        }
        cache.set(cache_key, payload, timeout=30)
        return Response(payload)


class LibraryNotificationViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = LibraryNotificationSerializer
    permission_classes = [IsLibraryAdmin]

    def get_queryset(self):
        return LibraryNotification.objects.filter(library=self.request.user.library)

    @action(detail=True, methods=["post"])
    def read(self, request, pk=None):
        notif = self.get_object()
        if not notif.is_read:
            notif.is_read = True
            notif.save(update_fields=["is_read"])
        return Response(self.get_serializer(notif).data)


class SubscriptionAPIView(APIView):
    permission_classes = [IsLibraryAdmin]

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def get(self, request):
        lib = request.user.library
        plans = Plan.objects.filter(is_active=True, is_draft=False).order_by("display_order", "price")
        sub = Subscription.objects.filter(library=lib).select_related("plan").first()
        active_plan = get_active_plan(lib)
        return Response({
            "current_subscription": SubscriptionSerializer(sub).data if sub else None,
            "active_plan": PlanSerializer(active_plan).data if active_plan else None,
            "available_plans": PlanSerializer(plans, many=True).data,
        })


class GoogleDriveBackupAPIView(APIView):
    """GET status, POST action=sync|toggle_auto|disconnect for Admin or Portal Member."""
    permission_classes = [IsLibraryAdminOrPortalMember]

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def get(self, request):
        conn = GoogleDriveBackupConnection.objects.filter(user=request.user).first()
        return Response({
            "oauth_configured": oauth_is_configured(),
            "target_folder_name": get_target_drive_folder_name(request.user),
            "connection": GoogleDriveBackupConnectionSerializer(conn).data if conn else None,
        })

    @extend_schema(request=OpenApiTypes.OBJECT, responses=OpenApiTypes.OBJECT)
    def post(self, request):
        action_name = (request.data.get("action") or "sync").strip().lower()
        if action_name == "sync":
            ok, msg = sync_user_backup_to_drive(request.user)
            return Response({"success": ok, "message": msg}, status=status.HTTP_200_OK if ok else status.HTTP_400_BAD_REQUEST)
        conn = GoogleDriveBackupConnection.objects.filter(user=request.user).first()
        if action_name == "toggle_auto":
            if not conn:
                return Response({"detail": "Google Drive is not connected."}, status=status.HTTP_404_NOT_FOUND)
            conn.auto_sync_enabled = not conn.auto_sync_enabled
            conn.save(update_fields=["auto_sync_enabled", "updated_at"])
            return Response(GoogleDriveBackupConnectionSerializer(conn).data)
        if action_name == "disconnect":
            GoogleDriveBackupConnection.objects.filter(user=request.user).delete()
            return Response({"disconnected": True})
        return Response({"detail": "Unknown action."}, status=status.HTTP_400_BAD_REQUEST)
