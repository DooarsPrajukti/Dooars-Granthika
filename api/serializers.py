"""
api/serializers.py
──────────────────
DRF Serializers across all Dooars Granthika domain apps.
Optimized to read annotated counts where available and exclude binary BLOBs & secrets.
"""

from __future__ import annotations

from rest_framework import serializers

from accounts.models import Library, LibraryRuleSettings
from books.models import Book, BookCopy, Category, StockAudit, StockAuditItem
from core.models import GoogleDriveBackupConnection
from dashboards.models import LibraryNotification
from finance.models import BookPurchase, Expense, Fine, Payment, Vendor
from members.models import AcademicYear, Course, Department, Member, Semester
from portal.models import (
    BookAcquisitionRequest,
    BookPreBooking,
    BookReview,
    Classroom,
    ClearanceRequest,
    PortalNotification,
    StudyMaterial,
)
from subscriptions.models import Plan, Subscription
from transactions.models import MissingBook, Transaction


# ── Accounts & Subscriptions ──────────────────────────────────────────────────

class LibrarySerializer(serializers.ModelSerializer):
    is_academic_institution = serializers.BooleanField(read_only=True)

    class Meta:
        model = Library
        fields = [
            "id", "library_code", "library_name", "institute_name", "institute_type",
            "is_academic_institution", "institute_email", "phone_number",
            "address", "district", "state", "country", "created_at", "updated_at",
        ]
        read_only_fields = ["id", "library_code", "created_at", "updated_at"]


class LibraryRuleSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = LibraryRuleSettings
        fields = [
            "max_books_per_member", "student_borrow_limit", "teacher_borrow_limit",
            "borrowing_period", "max_renewal_count", "late_fine", "grace_period",
            "auto_fine", "allow_renewal", "allow_partial_payment",
            "auto_mark_lost", "allow_advance_booking",
        ]


class PlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = Plan
        fields = [
            "id", "name", "slug", "tier", "tagline", "price", "billing_cycle",
            "duration_days", "is_free", "max_members", "max_books", "max_book_copies",
            "allow_reports", "allow_export", "allow_sms", "allow_email_reminders",
            "allow_api_access", "allow_custom_branding", "allow_advance_booking",
            "allow_student_portal", "allow_teacher_portal", "allow_member_portal",
        ]


class SubscriptionSerializer(serializers.ModelSerializer):
    plan = PlanSerializer(read_only=True)
    is_active = serializers.BooleanField(read_only=True)

    class Meta:
        model = Subscription
        fields = ["id", "plan", "status", "start_date", "expiry_date", "is_active", "renewal_count"]


# ── Books & Stock Audits ──────────────────────────────────────────────────────

class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "name", "slug"]
        read_only_fields = ["id", "slug"]


class BookCopySerializer(serializers.ModelSerializer):
    book_title = serializers.CharField(source="book.title", read_only=True)

    class Meta:
        model = BookCopy
        fields = ["id", "book", "book_title", "copy_id", "copy_number", "status", "borrowed_at", "returned_at", "created_at"]
        read_only_fields = ["id", "copy_id", "created_at"]


class BookSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source="category.name", read_only=True, default="")
    copy_count = serializers.SerializerMethodField()
    available_copy_count = serializers.SerializerMethodField()
    borrowed_copy_count = serializers.SerializerMethodField()
    avg_rating = serializers.FloatField(read_only=True, required=False, allow_null=True)
    review_count = serializers.IntegerField(read_only=True, required=False)

    class Meta:
        model = Book
        fields = [
            "id", "title", "author", "isbn", "category", "category_name",
            "publisher", "publication_year", "language", "edition", "shelf_location",
            "description", "price", "copy_count", "available_copy_count",
            "borrowed_copy_count", "avg_rating", "review_count",
            "created_at", "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def get_copy_count(self, obj) -> int:
        return getattr(obj, "ann_total_copies", None) if hasattr(obj, "ann_total_copies") else obj.copy_count

    def get_available_copy_count(self, obj) -> int:
        return getattr(obj, "ann_avail_copies", None) if hasattr(obj, "ann_avail_copies") else obj.available_copy_count

    def get_borrowed_copy_count(self, obj) -> int:
        return getattr(obj, "ann_borrowed_copies", None) if hasattr(obj, "ann_borrowed_copies") else obj.borrowed_copy_count


class StockAuditItemSerializer(serializers.ModelSerializer):
    copy_id = serializers.CharField(source="book_copy.copy_id", read_only=True)
    book_title = serializers.CharField(source="book_copy.book.title", read_only=True)
    shelf_location = serializers.CharField(source="book_copy.book.shelf_location", read_only=True)

    class Meta:
        model = StockAuditItem
        fields = ["id", "book_copy", "copy_id", "book_title", "shelf_location", "expected_status", "verified", "verified_at", "finding", "remarks"]


class StockAuditSerializer(serializers.ModelSerializer):
    total_items = serializers.IntegerField(read_only=True)
    verified_count = serializers.IntegerField(read_only=True)
    missing_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = StockAudit
        fields = [
            "id", "title", "shelf_filter", "category", "status", "notes",
            "total_items", "verified_count", "missing_count", "started_at", "completed_at",
        ]
        read_only_fields = ["id", "status", "started_at", "completed_at"]


# ── Members & Academic Lookups ────────────────────────────────────────────────

class DepartmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Department
        fields = ["id", "name", "code"]


class CourseSerializer(serializers.ModelSerializer):
    class Meta:
        model = Course
        fields = ["id", "name", "duration"]


class AcademicYearSerializer(serializers.ModelSerializer):
    class Meta:
        model = AcademicYear
        fields = ["id", "name", "order"]


class SemesterSerializer(serializers.ModelSerializer):
    class Meta:
        model = Semester
        fields = ["id", "name", "order"]


class MemberSerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(read_only=True)
    department_name = serializers.CharField(source="department.name", read_only=True, default="")
    course_name = serializers.CharField(source="course.name", read_only=True, default="")
    year_name = serializers.CharField(source="year.name", read_only=True, default="")
    semester_name = serializers.CharField(source="semester.name", read_only=True, default="")
    has_portal_user = serializers.SerializerMethodField()

    class Meta:
        model = Member
        fields = [
            "id", "member_id", "role", "first_name", "last_name", "full_name",
            "email", "phone", "alternate_phone", "guardian_phone",
            "date_of_birth", "gender", "address",
            "department", "department_name", "course", "course_name",
            "year", "year_name", "semester", "semester_name",
            "roll_number", "admission_year", "specialization", "academic_notes",
            "status", "inactive_reason_type", "inactive_reason",
            "leave_days", "leave_start_date", "leave_end_date", "retired_at",
            "clearance_status", "clearance_date", "has_portal_user",
            "date_joined", "updated_at",
        ]
        read_only_fields = [
            "id", "member_id", "clearance_status", "clearance_date",
            "retired_at", "date_joined", "updated_at",
        ]

    def get_has_portal_user(self, obj) -> bool:
        return bool(obj.user_id)

    def validate_email(self, value: str) -> str:
        email = (value or "").strip().lower()
        request = self.context.get("request")
        owner = getattr(request, "user", None)
        if owner is not None and owner.is_authenticated:
            qs = Member.objects.filter(owner=owner, email__iexact=email)
            if self.instance is not None and self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError("A member with this email already exists in your library.")
            lib_emails = {
                (owner.email or "").strip().lower(),
                (getattr(getattr(owner, "library", None), "institute_email", "") or "").strip().lower(),
            }
            if email in {e for e in lib_emails if e}:
                raise serializers.ValidationError("This email is already used by your library administrator account.")
        return email


# ── Transactions & Missing Books ──────────────────────────────────────────────

class TransactionSerializer(serializers.ModelSerializer):
    member_id_code = serializers.CharField(source="member.member_id", read_only=True)
    member_name = serializers.CharField(source="member.full_name", read_only=True)
    book_title = serializers.CharField(source="book.title", read_only=True)
    book_author = serializers.CharField(source="book.author", read_only=True)
    copy_id = serializers.CharField(source="book_copy.copy_id", read_only=True, default="")
    overdue_days = serializers.IntegerField(read_only=True)
    fine_amount = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)

    class Meta:
        model = Transaction
        fields = [
            "id", "transaction_id", "member", "member_id_code", "member_name",
            "book", "book_title", "book_author", "book_copy", "copy_id",
            "issue_date", "due_date", "due_at", "return_date", "lost_date",
            "loan_duration_days", "fine_rate_per_day", "status", "return_condition",
            "renewal_count", "damage_charge", "fine_amount", "fine_paid", "fine_paid_date",
            "overdue_days", "issued_by", "returned_to", "notes", "return_notes",
            "created_at",
        ]


class MissingBookSerializer(serializers.ModelSerializer):
    transaction_code = serializers.CharField(source="transaction.transaction_id", read_only=True)
    book_title = serializers.CharField(source="book.title", read_only=True)
    member_name = serializers.CharField(source="transaction.member.full_name", read_only=True)

    class Meta:
        model = MissingBook
        fields = [
            "id", "transaction", "transaction_code", "book", "book_title",
            "member_name", "status", "reported_date", "reason", "notes",
            "penalty_amount", "penalty_paid", "penalty_reason", "created_at",
        ]


# ── Finance ───────────────────────────────────────────────────────────────────

class FineSerializer(serializers.ModelSerializer):
    transaction_code = serializers.CharField(source="transaction.transaction_id", read_only=True, default="")

    class Meta:
        model = Fine
        fields = [
            "id", "fine_id", "transaction", "transaction_code", "fine_type",
            "amount", "status", "paid_date", "payment_method", "payment_ref",
            "member_name", "member_id_snapshot", "book_title", "created_at",
        ]


class PaymentSerializer(serializers.ModelSerializer):
    fine_code = serializers.CharField(source="fine.fine_id", read_only=True, default="")

    class Meta:
        model = Payment
        fields = [
            "id", "fine", "fine_code", "receipt_number", "amount", "method",
            "status", "transaction_date", "collected_by", "member_name",
            "member_id_snapshot", "book_title", "fine_type_snapshot",
            "gateway_order_id", "gateway_payment_id",
        ]


class ExpenseSerializer(serializers.ModelSerializer):
    class Meta:
        model = Expense
        fields = ["id", "date", "description", "category", "amount", "notes", "recorded_by", "created_at"]
        read_only_fields = ["id", "created_at"]


class VendorSerializer(serializers.ModelSerializer):
    class Meta:
        model = Vendor
        fields = ["id", "name", "contact_person", "phone", "email", "gstin", "address", "notes", "created_at"]
        read_only_fields = ["id", "created_at"]


class BookPurchaseSerializer(serializers.ModelSerializer):
    vendor_name = serializers.CharField(source="vendor.name", read_only=True, default="")

    class Meta:
        model = BookPurchase
        fields = [
            "id", "vendor", "vendor_name", "book", "title_snapshot", "invoice_number",
            "purchase_date", "quantity", "unit_cost", "total_amount",
            "payment_status", "expense", "notes", "created_at",
        ]
        read_only_fields = ["id", "expense", "created_at"]


# ── Portal, Notifications & Drive Backup ──────────────────────────────────────

class BookPreBookingSerializer(serializers.ModelSerializer):
    book_title = serializers.CharField(source="book.title", read_only=True)
    copy_id = serializers.CharField(source="book_copy.copy_id", read_only=True, default="")

    class Meta:
        model = BookPreBooking
        fields = ["id", "book", "book_title", "book_copy", "copy_id", "status", "notes", "notified_at", "expires_at", "created_at"]


class ClearanceRequestSerializer(serializers.ModelSerializer):
    member_id_code = serializers.CharField(source="member.member_id", read_only=True)
    member_name = serializers.CharField(source="member.full_name", read_only=True)

    class Meta:
        model = ClearanceRequest
        fields = ["id", "member", "member_id_code", "member_name", "reason", "notes", "status", "admin_note", "created_at", "resolved_at"]
        read_only_fields = ["id", "member", "status", "admin_note", "created_at", "resolved_at"]


class BookReviewSerializer(serializers.ModelSerializer):
    member_name = serializers.CharField(source="member.full_name", read_only=True)
    book_title = serializers.CharField(source="book.title", read_only=True)

    class Meta:
        model = BookReview
        fields = ["id", "book", "book_title", "member", "member_name", "rating", "review_text", "updated_at"]
        read_only_fields = ["id", "member", "updated_at"]


class BookAcquisitionRequestSerializer(serializers.ModelSerializer):
    member_name = serializers.CharField(source="member.full_name", read_only=True)
    member_id_code = serializers.CharField(source="member.member_id", read_only=True)

    class Meta:
        model = BookAcquisitionRequest
        fields = ["id", "member", "member_id_code", "member_name", "title", "author", "isbn", "reason", "status", "admin_note", "created_at", "updated_at"]
        read_only_fields = ["id", "member", "status", "admin_note", "created_at", "updated_at"]


class ClassroomSerializer(serializers.ModelSerializer):
    teacher_name = serializers.CharField(source="teacher.full_name", read_only=True)
    student_count = serializers.IntegerField(read_only=True)
    material_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Classroom
        fields = ["id", "name", "subject", "section", "description", "class_code", "teacher_name", "student_count", "material_count", "is_active", "created_at"]


class StudyMaterialSerializer(serializers.ModelSerializer):
    class Meta:
        model = StudyMaterial
        fields = ["id", "classroom", "title", "description", "material_type", "file_name", "file_size", "external_url", "created_at"]


class LibraryNotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = LibraryNotification
        fields = ["id", "title", "message", "notif_type", "link_url", "is_read", "created_at"]


class PortalNotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = PortalNotification
        fields = ["id", "title", "message", "notif_type", "link_url", "is_read", "created_at"]


class GoogleDriveBackupConnectionSerializer(serializers.ModelSerializer):
    is_connected = serializers.BooleanField(read_only=True)

    class Meta:
        model = GoogleDriveBackupConnection
        fields = [
            "is_connected", "google_email", "drive_folder_id", "drive_folder_name",
            "auto_sync_enabled", "last_synced_at", "last_sync_status", "last_sync_message",
        ]
