"""
members/models.py
─────────────────
Multi-tenant library member management models.

Each top-level entity (Department, Course, AcademicYear, Semester, Member,
Transaction) is scoped to a Django User ("owner") so multiple library
administrators can share one database instance without seeing each other's data.

Photo Storage Note:
    Member.photo is a BinaryField — the raw image bytes are stored directly
    in MySQL as a LONGBLOB column.  Member.photo_mime_type records the MIME
    type (e.g. "image/jpeg") so the photo can be served with the correct
    Content-Type header.

    Use the `member_photo` view to serve photos:
        <img src="{% url 'members:member_photo' member.pk %}">

    No MEDIA_ROOT / MEDIA_URL configuration is required for photos.
"""

import os
import secrets
import base64
import hashlib
from datetime import timedelta
from decimal import Decimal
from django.db import models
from django.contrib.auth.models import User
from django.core.validators import RegexValidator
from django.utils import timezone


# ══════════════════════════════════════════════════════════════════════════════
# Validators (shared)
# ══════════════════════════════════════════════════════════════════════════════

_phone_validator = RegexValidator(
    regex=r"^\d{10}$",
    message="Phone number must be exactly 10 digits.",
)


def encrypt_application_identity_document(raw_bytes: bytes) -> bytes:
    """Encrypt applicant identity data before it is persisted in the database."""
    from django.conf import settings
    from cryptography.fernet import Fernet
    configured = getattr(settings, "FERNET_KEY", None)
    key = configured.encode("ascii") if configured else base64.urlsafe_b64encode(
        hashlib.sha256((settings.SECRET_KEY + ":member-application-id-v1").encode("utf-8")).digest()
    )
    return Fernet(key).encrypt(bytes(raw_bytes))


def decrypt_application_identity_document(ciphertext: bytes) -> bytes:
    from django.conf import settings
    from cryptography.fernet import Fernet
    configured = getattr(settings, "FERNET_KEY", None)
    key = configured.encode("ascii") if configured else base64.urlsafe_b64encode(
        hashlib.sha256((settings.SECRET_KEY + ":member-application-id-v1").encode("utf-8")).digest()
    )
    return Fernet(key).decrypt(bytes(ciphertext))


# ══════════════════════════════════════════════════════════════════════════════
# Lookup / Reference Models
# ══════════════════════════════════════════════════════════════════════════════

class Department(models.Model):
    """
    Academic department — owner-scoped.
    Each owner (library admin) manages their own set of departments.
    """

    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="departments",
        help_text="Library admin who owns this record.",
    )
    name = models.CharField(max_length=200, help_text="Full department name.")
    code = models.CharField(max_length=20, help_text="Short department code (e.g. CSE, MBA).")
    description = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("owner", "code")]
        ordering = ["name"]
        verbose_name = "Department"
        verbose_name_plural = "Departments"

    def __str__(self):
        return f"{self.name} ({self.code})"


class Course(models.Model):
    """
    Academic course — owner-scoped.
    Duration is stored in years (e.g. 3 for B.Tech, 2 for MBA).
    """

    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="courses",
        help_text="Library admin who owns this record.",
    )
    name = models.CharField(max_length=200, help_text="Full course name.")
    code = models.CharField(max_length=20, help_text="Short course code (e.g. BTECH, MBA).")
    duration = models.PositiveSmallIntegerField(
        default=3,
        help_text="Duration of the course in years.",
    )
    description = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("owner", "code")]
        ordering = ["name"]
        verbose_name = "Course"
        verbose_name_plural = "Courses"

    def __str__(self):
        return f"{self.name} ({self.code})"


class AcademicYear(models.Model):
    """
    Flexible academic year label — owner-scoped.
    Examples: "1st Year", "2nd Year", "Final Year".
    Using a FK model instead of an integer so institutions can define
    their own labels (e.g. Foundation Year, Lateral Entry, etc.).
    """

    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="academic_years",
        help_text="Library admin who owns this record.",
    )
    name = models.CharField(
        max_length=100,
        help_text='Display label, e.g. "1st Year", "Final Year".',
    )
    order = models.PositiveSmallIntegerField(
        default=0,
        help_text="Sort order — lower value appears first.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("owner", "name")]
        ordering = ["order", "name"]
        verbose_name = "Academic Year"
        verbose_name_plural = "Academic Years"

    def __str__(self):
        return self.name


class Semester(models.Model):
    """
    Flexible semester label — owner-scoped.
    Examples: "Semester 1", "Odd Semester", "Spring 2025".
    """

    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="semesters",
        help_text="Library admin who owns this record.",
    )
    name = models.CharField(
        max_length=100,
        help_text='Display label, e.g. "Semester 1", "Spring 2025".',
    )
    order = models.PositiveSmallIntegerField(
        default=0,
        help_text="Sort order — lower value appears first.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("owner", "name")]
        ordering = ["order", "name"]
        verbose_name = "Semester"
        verbose_name_plural = "Semesters"

    def __str__(self):
        return self.name


# ══════════════════════════════════════════════════════════════════════════════
# Core Member Model
# ══════════════════════════════════════════════════════════════════════════════

class Member(models.Model):
    """
    Library member — owner-scoped (multi-tenant).

    Design decisions
    ────────────────
    • `owner`           – FK to User; every queryset MUST filter on this field.
    • `year`            – FK to AcademicYear (flexible labels, not integer choices).
    • `semester`        – FK to Semester (flexible labels).
    • `specialization`  – free-text optional subject/specialization field.
    • `academic_notes`  – free-text additional academic remarks.
    • `photo`           – BinaryField: stores raw image bytes as LONGBLOB in MySQL.
                          `photo_mime_type` stores the MIME type for serving.
                          Serve via the `member_photo` view.
    • `member_id`       – auto-generated on first save if not provided.
    • `inactive_since`  – automatically set/cleared via save() hook.
    """

    ROLE_CHOICES = [
        ("student", "Student"),
        ("teacher", "Teacher / Faculty"),
        ("general", "General Member"),
    ]

    GENDER_CHOICES = [
        ("M", "Male"),
        ("F", "Female"),
        ("O", "Other"),
    ]

    STATUS_CHOICES = [
        ("active", "Active"),
        ("inactive", "Inactive"),
        ("blocked", "Blocked"),
        ("passout", "Pass Out"),
        ("retired", "Retired"),
        ("membership_closed", "Membership Closed"),
    ]

    INACTIVE_REASON_TRANSFERRED = "transferred"
    INACTIVE_REASON_ON_LEAVE = "on_leave"
    INACTIVE_REASON_CHOICES = [
        (INACTIVE_REASON_TRANSFERRED, "Transferred"),
        (INACTIVE_REASON_ON_LEAVE, "On Leave"),
    ]

    CLEARANCE_STATUS_CHOICES = [
        ("pending", "Pending"),
        ("cleared", "Cleared"),
    ]

    # ── Tenancy & Portal Login ───────────────────────────────────────────────
    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="members",
        help_text="Library admin who owns this member record.",
    )
    user = models.OneToOneField(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="member_profile",
        help_text="Linked portal login user account for this student/teacher/member.",
    )

    # ── Role ─────────────────────────────────────────────────────────────────
    role = models.CharField(
        max_length=20,
        choices=ROLE_CHOICES,
        default="student",
        help_text="Member role: Student, Teacher/Faculty, or General Member.",
        db_index=True,
    )

    # ── Identity ─────────────────────────────────────────────────────────────
    member_id = models.CharField(
        max_length=50,
        blank=True,
        help_text="Unique member ID per owner. Auto-generated if left blank.",
    )
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    email = models.EmailField(help_text="Must be unique per owner.")

    # ── Contact ───────────────────────────────────────────────────────────────
    phone = models.CharField(
        validators=[_phone_validator],
        max_length=10,
        help_text="10-digit mobile number.",
    )
    alternate_phone = models.CharField(
        validators=[_phone_validator],
        max_length=10,
        blank=True,
        null=True,
        help_text="Optional alternate 10-digit number.",
    )
    guardian_phone = models.CharField(
        validators=[_phone_validator],
        max_length=10,
        blank=True,
        null=True,
        help_text="Parent/guardian 10-digit number.",
    )

    # ── Personal details ──────────────────────────────────────────────────────
    date_of_birth = models.DateField()
    gender = models.CharField(max_length=1, choices=GENDER_CHOICES)
    address = models.TextField(blank=True, null=True)

    # ── Cover image stored as binary blob ─────────────────────────────────────
    # MySQL stores this as LONGBLOB (up to 4 GB — more than enough for photos).
    # In Python, reading this field returns a `memoryview`; cast with bytes().
    # Serve via the `member_photo` view: {% url 'members:member_photo' member.pk %}
    photo           = models.BinaryField(null=True, blank=True, editable=True)
    photo_mime_type = models.CharField(
        max_length=50,
        blank=True,
        default="image/jpeg",
        help_text="MIME type of the stored photo (e.g. image/jpeg, image/png).",
    )
    GOVT_ID_TYPE_CHOICES = [
        ("aadhaar", "Aadhaar Card"),
        ("voter", "Voter ID Card"),
        ("passport", "Passport"),
        ("driving", "Driving Licence"),
        ("other", "Other Government-Issued Photo ID"),
    ]
    govt_id_type = models.CharField(
        max_length=20,
        choices=GOVT_ID_TYPE_CHOICES,
        blank=True,
        default="",
        help_text="Government-issued ID card type (for General Members).",
    )
    govt_id_document = models.BinaryField(
        null=True,
        blank=True,
        help_text="Encrypted government-issued photo ID card (JPG/PNG/WebP/PDF) for General Members.",
    )
    govt_id_document_mime = models.CharField(
        max_length=50,
        blank=True,
        default="",
    )
    govt_id_document_name = models.CharField(
        max_length=180,
        blank=True,
        default="",
    )

    # ── Academic information ──────────────────────────────────────────────────
    department = models.ForeignKey(
        Department,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="members",
    )
    course = models.ForeignKey(
        Course,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="members",
    )
    year = models.ForeignKey(
        AcademicYear,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="members",
        help_text='Academic year (e.g. "1st Year", "Final Year").',
    )
    semester = models.ForeignKey(
        Semester,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="members",
        help_text='Current semester (e.g. "Semester 3").',
    )
    roll_number = models.CharField(max_length=50, blank=True, null=True)
    admission_year = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Year of admission (e.g. 2022).",
    )
    specialization = models.CharField(
        max_length=200,
        blank=True,
        null=True,
        help_text="Specialization or elective subject (optional).",
    )
    academic_notes = models.TextField(
        blank=True,
        null=True,
        help_text="Additional academic remarks or notes.",
    )

    # ── Library status ────────────────────────────────────────────────────────
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="active",
    )
    date_joined = models.DateTimeField(
        auto_now_add=True,
        help_text="Timestamp when the member record was created.",
    )
    membership_valid_from = models.DateField(
        null=True,
        blank=True,
        help_text="Start date of the current active membership term.",
    )
    membership_expires_at = models.DateField(
        null=True,
        blank=True,
        help_text="Expiry date of the current membership term (for non-academic / time-bound members).",
    )
    inactive_since = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Automatically set when status changes to 'inactive'.",
    )
    inactive_reason = models.TextField(
        blank=True,
        null=True,
        help_text="Reason for marking the member inactive.",
    )
    inactive_reason_type = models.CharField(
        max_length=20,
        choices=INACTIVE_REASON_CHOICES,
        blank=True,
        default="",
        help_text="Structured inactive reason for teachers (Transferred or On Leave).",
    )
    leave_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Total leave days when a teacher is inactive due to On Leave.",
    )
    leave_start_date = models.DateField(
        null=True,
        blank=True,
        help_text="Start date of teacher leave.",
    )
    leave_end_date = models.DateField(
        null=True,
        blank=True,
        help_text="Calculated end date of teacher leave.",
    )
    retired_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Automatically set when a teacher's status changes to 'retired'.",
    )

    # ── Clearance ─────────────────────────────────────────────────────────────
    clearance_status = models.CharField(
        max_length=20,
        choices=CLEARANCE_STATUS_CHOICES,
        default="pending",
        help_text="Library clearance status (all books returned, dues cleared).",
    )
    clearance_date = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp when clearance was granted.",
    )
    cleared_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cleared_members",
        help_text="Staff member who granted clearance.",
    )

    # ── Metadata ──────────────────────────────────────────────────────────────
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # ─────────────────────────────────────────────────────────────────────────

    class Meta:
        unique_together = [
            ("owner", "member_id"),
            ("owner", "email"),
        ]
        ordering = ["-created_at"]
        verbose_name = "Member"
        verbose_name_plural = "Members"

    # ── String representation ─────────────────────────────────────────────────

    def __str__(self):
        return f"{self.full_name} ({self.member_id})"

    # ── Computed properties ───────────────────────────────────────────────────

    @property
    def full_name(self) -> str:
        """Return the member's full name."""
        return f"{self.first_name} {self.last_name}"

    @property
    def passout_label(self) -> str:
        """
        Returns a human-readable status label.
        For passout members the label is role-aware.
        """
        if self.status == "retired":
            return "Retired"
        if self.status != "passout":
            return self.get_status_display()
        return {
            "student": "Alumni",
            "teacher": "Ex-Teacher",
            "general": "Former Member",
        }.get(self.role, "Passout")

    @property
    def teacher_reason_display(self) -> str:
        """Readable status/reason summary for inactive or retired teachers."""
        if self.status == "retired":
            return "Retired"
        if self.status == "inactive":
            if self.inactive_reason_type == self.INACTIVE_REASON_TRANSFERRED:
                return "Transferred"
            if self.inactive_reason_type == self.INACTIVE_REASON_ON_LEAVE:
                if self.leave_days:
                    unit = "day" if self.leave_days == 1 else "days"
                    return f"On Leave ({self.leave_days} {unit})"
                return "On Leave"
            return self.inactive_reason or "Inactive"
        return self.get_status_display()

    @property
    def books_issued_count(self) -> int:
        """Number of books currently issued or overdue to this member."""
        try:
            return self.issue_transactions.filter(
                status__in=["issued", "overdue"],
            ).count()
        except Exception:
            return self.transactions.filter(
                status__in=["issued", "overdue"],
                owner=self.owner,
            ).count()

    @property
    def total_transactions(self) -> int:
        """Lifetime total number of transactions for this member."""
        try:
            return self.issue_transactions.count()
        except Exception:
            return self.transactions.filter(owner=self.owner).count()

    @property
    def age(self):
        """Member's age in years, or None if date_of_birth not set."""
        if not self.date_of_birth:
            return None
        today = timezone.now().date()
        dob = self.date_of_birth
        return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))

    @property
    def passout_year(self):
        """
        Expected graduation year: admission_year + course.duration.
        Returns None if either value is missing.
        """
        if self.admission_year and self.course_id and self.course:
            return self.admission_year + self.course.duration
        return None

    @property
    def is_membership_expired(self) -> bool:
        if not self.membership_expires_at:
            return False
        return timezone.localdate() > self.membership_expires_at

    @property
    def membership_days_remaining(self):
        if not self.membership_expires_at:
            return None
        return max(0, (self.membership_expires_at - timezone.localdate()).days)

    # ── Save hook ─────────────────────────────────────────────────────────────

    @staticmethod
    def _generate_member_id(owner, role: str) -> str:
        """
        Generate a unique unified Member / Login ID with the format:
            DG<LIB3><ROLE><MM><YY><RRRR>

        Where:
            DG    – fixed Dooars Granthika app prefix
            LIB3  – first 3 letters of the library/institution name (uppercased)
            ROLE  – ST (student) | TC (teacher) | MEM (general member)
            MM    – zero-padded current month (e.g. 12)
            YY    – last two digits of current year (e.g. 26)
            RRRR  – 4 cryptographically-secure random digits

        Examples:
            DGABCST12264829   (student, library "abc", Dec 2026)
            DGABCTC12267314   (teacher, library "abc", Dec 2026)
            DGFALMEM12269041  (general member, library "Falakata", Dec 2026)
        """
        from core.id_generator import generate_role_id

        raw_name = ""
        try:
            library = owner.library  # accounts.Library OneToOneField
            raw_name = (getattr(library, "library_name", "") or "").strip()
        except Exception:
            pass
        if not raw_name:
            raw_name = getattr(owner, "username", "") or "LIB"

        normalized_role = role if role in ("student", "teacher", "general") else "general"

        return generate_role_id(
            raw_name,
            normalized_role,
            when=timezone.now(),
            exists_fn=lambda c: (
                Member.objects.filter(member_id__iexact=c).exists()
                or User.objects.filter(username__iexact=c).exists()
            ),
        )

    def clean(self):
        super().clean()
        if self.email and self.owner_id:
            clean_email = self.email.strip().lower()
            self.email = clean_email
            qs = Member.objects.filter(owner_id=self.owner_id).filter(
                models.Q(email__iexact=clean_email) | models.Q(user__email__iexact=clean_email)
            )
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            existing = qs.first()
            if existing is not None:
                from django.core.exceptions import ValidationError as DjangoValidationError
                raise DjangoValidationError(
                    {
                        "email": (
                            f"This email is already registered to a {existing.get_role_display()} "
                            f"({existing.member_id}) in this library. Two accounts (such as a Teacher "
                            f"and a Student) cannot share the same email in one library."
                        )
                    }
                )
            admin_emails = {
                (getattr(self.owner, "email", "") or "").strip().lower(),
            }
            try:
                lib = self.owner.library
                if getattr(lib, "institute_email", None):
                    admin_emails.add(lib.institute_email.strip().lower())
            except Exception:
                pass
            if clean_email in {e for e in admin_emails if e}:
                from django.core.exceptions import ValidationError as DjangoValidationError
                raise DjangoValidationError(
                    {"email": "This email is already used by your library administrator account."}
                )

    def save(self, *args, **kwargs):
        if self.email:
            self.email = self.email.strip().lower()
        # Auto-generate member_id on first save if not provided
        if not self.member_id:
            self.member_id = self._generate_member_id(self.owner, self.role)

        # Manage inactive_since / leave / retired metadata automatically
        if self.status == "inactive":
            if not self.inactive_since:
                self.inactive_since = timezone.now()
            self.retired_at = None
            if self.inactive_reason_type == self.INACTIVE_REASON_ON_LEAVE:
                if self.leave_days:
                    if not self.leave_start_date:
                        self.leave_start_date = timezone.now().date()
                    self.leave_end_date = self.leave_start_date + timedelta(
                        days=max(0, int(self.leave_days) - 1)
                    )
                    unit = "day" if int(self.leave_days) == 1 else "days"
                    self.inactive_reason = f"On Leave ({int(self.leave_days)} {unit})"
                elif not self.inactive_reason:
                    self.inactive_reason = "On Leave"
            elif self.inactive_reason_type == self.INACTIVE_REASON_TRANSFERRED:
                self.leave_days = None
                self.leave_start_date = None
                self.leave_end_date = None
                if not self.inactive_reason:
                    self.inactive_reason = "Transferred"
        elif self.status == "retired":
            if not self.retired_at:
                self.retired_at = timezone.now()
            self.inactive_since = None
            self.inactive_reason = None
            self.inactive_reason_type = ""
            self.leave_days = None
            self.leave_start_date = None
            self.leave_end_date = None
        else:
            # Clear inactive / retired metadata when active or other non-inactive state
            self.inactive_since = None
            self.inactive_reason = None
            self.inactive_reason_type = ""
            self.leave_days = None
            self.leave_start_date = None
            self.leave_end_date = None
            self.retired_at = None

        super().save(*args, **kwargs)


# ══════════════════════════════════════════════════════════════════════════════
# Transaction Model
# ══════════════════════════════════════════════════════════════════════════════

class Transaction(models.Model):
    """
    Book issue / return transaction — owner-scoped.

    Lifecycle:  issued → (overdue auto-flagged on save) → returned | lost

    Fine calculation is intentionally left to the application layer so that
    fine rules (per-day rate, grace period, max cap) can be configured
    without schema changes.
    """

    STATUS_CHOICES = [
        ("issued", "Issued"),
        ("returned", "Returned"),
        ("overdue", "Overdue"),
        ("lost", "Lost"),
    ]

    # ── Tenancy ──────────────────────────────────────────────────────────────
    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="member_transactions",
        help_text="Library admin who owns this transaction.",
    )

    # ── Core details ──────────────────────────────────────────────────────────
    member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name="transactions",
    )
    book_title = models.CharField(max_length=500)
    book_author = models.CharField(max_length=500, blank=True, null=True)
    book_isbn = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        help_text="ISBN-10 or ISBN-13.",
    )
    book_accession_number = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        help_text="Library accession / barcode number of the physical copy.",
    )

    # ── Dates ─────────────────────────────────────────────────────────────────
    issue_date = models.DateTimeField(
        auto_now_add=True,
        help_text="Timestamp when the book was issued.",
    )
    due_date = models.DateField(help_text="Date by which the book must be returned.")
    return_date = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Actual return timestamp. Auto-set on save when status = 'returned'.",
    )

    # ── Status & fines ────────────────────────────────────────────────────────
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="issued",
    )
    fine_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        help_text="Fine amount in local currency.",
    )
    fine_paid = models.BooleanField(
        default=False,
        help_text="True once the fine has been collected.",
    )
    fine_paid_date = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp when the fine was paid.",
    )

    # ── Notes ─────────────────────────────────────────────────────────────────
    issue_notes = models.TextField(
        blank=True,
        null=True,
        help_text="Condition of the book at the time of issue, etc.",
    )
    return_notes = models.TextField(
        blank=True,
        null=True,
        help_text="Condition of the book at the time of return, damage notes, etc.",
    )

    # ── Staff ─────────────────────────────────────────────────────────────────
    issued_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="issued_transactions",
        help_text="Staff member who issued the book.",
    )
    returned_to = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="received_transactions",
        help_text="Staff member who received the returned book.",
    )

    # ── Metadata ──────────────────────────────────────────────────────────────
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # ─────────────────────────────────────────────────────────────────────────

    class Meta:
        ordering = ["-issue_date"]
        verbose_name = "Transaction"
        verbose_name_plural = "Transactions"

    # ── String representation ─────────────────────────────────────────────────

    def __str__(self):
        return f"{self.member.full_name} — {self.book_title} [{self.status}]"

    # ── Computed properties ───────────────────────────────────────────────────

    @property
    def is_overdue(self) -> bool:
        """True if the book is currently issued and past its due date."""
        if self.status in ("issued", "overdue"):
            return timezone.now().date() > self.due_date
        return False

    @property
    def days_overdue(self) -> int:
        """Number of days past the due date; 0 if not overdue."""
        if self.is_overdue:
            return (timezone.now().date() - self.due_date).days
        return 0

    @property
    def is_fine_pending(self) -> bool:
        """True if there is an unpaid fine on this transaction."""
        return self.fine_amount > 0 and not self.fine_paid

    # ── Save hook ─────────────────────────────────────────────────────────────

    def save(self, *args, **kwargs):
        # Auto-flag overdue books
        if self.status == "issued" and self.is_overdue:
            self.status = "overdue"

        # Auto-set return_date when marking as returned
        if self.status == "returned" and not self.return_date:
            self.return_date = timezone.now()

        # Auto-set fine_paid_date when fine is marked paid
        if self.fine_paid and not self.fine_paid_date:
            self.fine_paid_date = timezone.now()

        super().save(*args, **kwargs)


# ══════════════════════════════════════════════════════════════════════════════
# Non-Academic Member Self-Registration Request
# ══════════════════════════════════════════════════════════════════════════════

class MemberRegistrationRequest(models.Model):
    """
    Self-registration application submitted by a prospective general member for
    a non-academic (Public / Rural / Urban / Community / Special) library.
    Flow:
        Self-Register (+ Email OTP verify)
          -> Membership Fee Payment (if fee > 0)
          -> Admin Approval
          -> Permanent Member created (valid for membership_validity_days)
          -> Digital Membership Card PDF with QR sent via Email
    """

    STATUS_PENDING_PAYMENT = "pending_payment"
    STATUS_PENDING_APPROVAL = "pending_approval"
    STATUS_WAITING_LIST = "waiting_list"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_PENDING_PAYMENT, "Pending Payment"),
        (STATUS_PENDING_APPROVAL, "Pending Admin Approval"),
        (STATUS_WAITING_LIST, "Waiting List"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
    ]

    PAY_NOT_REQUIRED = "not_required"
    PAY_PENDING = "pending"
    PAY_SUBMITTED = "submitted"
    PAY_PAID = "paid"
    PAY_FAILED = "failed"
    PAYMENT_STATUS_CHOICES = [
        (PAY_NOT_REQUIRED, "No Fee Required"),
        (PAY_PENDING, "Awaiting Payment"),
        (PAY_SUBMITTED, "Payment Submitted (Verify Ref)"),
        (PAY_PAID, "Paid"),
        (PAY_FAILED, "Failed"),
    ]

    library = models.ForeignKey(
        "accounts.Library",
        on_delete=models.CASCADE,
        related_name="registration_requests",
    )
    request_code = models.CharField(max_length=24, unique=True, db_index=True, blank=True)
    access_token = models.CharField(max_length=64, unique=True, db_index=True, blank=True)

    # Applicant details
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    email = models.EmailField(db_index=True)
    phone = models.CharField(max_length=15, validators=[_phone_validator])
    date_of_birth = models.DateField()
    gender = models.CharField(max_length=1, choices=Member.GENDER_CHOICES, default="M")
    address = models.TextField(blank=True)
    occupation = models.CharField(max_length=200, blank=True)
    area_type = models.CharField(max_length=30, blank=True)
    govt_id = models.CharField(max_length=50, blank=True)
    photo = models.BinaryField(null=True, blank=True)
    photo_mime_type = models.CharField(max_length=50, null=True, blank=True)

    # Payment & Validity
    fee_amount = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("0.00"))
    payment_status = models.CharField(
        max_length=20,
        choices=PAYMENT_STATUS_CHOICES,
        default=PAY_PENDING,
        db_index=True,
    )
    payment_method = models.CharField(max_length=20, blank=True)
    gateway_order_id = models.CharField(max_length=120, blank=True, db_index=True)
    gateway_payment_id = models.CharField(max_length=120, blank=True)
    payment_reference = models.CharField(max_length=120, blank=True)
    receipt_number = models.CharField(max_length=40, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    validity_days = models.PositiveIntegerField(default=365)

    # Approval lifecycle
    status = models.CharField(
        max_length=25,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING_PAYMENT,
        db_index=True,
    )
    member = models.OneToOneField(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="registration_request",
    )
    reviewed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_member_registrations",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)

    # Independent delivery tracking for approval emails.
    credentials_email_sent = models.BooleanField(default=False)
    credentials_email_sent_at = models.DateTimeField(null=True, blank=True)
    credentials_email_error = models.TextField(blank=True, default="")

    membership_card_email_sent = models.BooleanField(default=False)
    membership_card_email_sent_at = models.DateTimeField(null=True, blank=True)
    membership_card_email_error = models.TextField(blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Member Registration Request"
        verbose_name_plural = "Member Registration Requests"

    def save(self, *args, **kwargs):
        if self.email:
            self.email = self.email.strip().lower()
        if not self.request_code:
            while True:
                code = f"REG-{secrets.token_hex(4).upper()}"
                if not MemberRegistrationRequest.objects.filter(request_code=code).exists():
                    self.request_code = code
                    break
        if not self.access_token:
            self.access_token = secrets.token_urlsafe(24)
        super().save(*args, **kwargs)

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    def __str__(self):
        return f"{self.request_code} — {self.full_name} ({self.library.library_name})"

# ==========================================================
# Student, Teacher and General Member Applications
# ==========================================================

class MemberApplication(models.Model):
    """Tenant-scoped application awaiting librarian review; no account exists yet."""

    CATEGORY_CHOICES = [("student", "Student"), ("teacher", "Teacher"), ("general", "General Member")]
    ID_TYPE_CHOICES = [
        ("aadhaar", "Aadhaar Card"),
        ("voter", "Voter ID Card"),
        ("passport", "Passport"),
        ("driving", "Driving Licence"),
        ("other", "Other Government-Issued Photo ID"),
    ]
    STATUS_SUBMITTED = "submitted"
    STATUS_ID_VERIFICATION = "id_verification"
    STATUS_DOCUMENT_VERIFICATION = "document_verification"
    STATUS_UNDER_REVIEW = "under_review"
    STATUS_WAITING_LIST = "waiting_list"
    STATUS_INFORMATION_REQUIRED = "information_required"
    STATUS_RESPONSE_RECEIVED = "response_received"
    STATUS_PAYMENT_PENDING = "payment_pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_ACCOUNT_ACTIVATED = "account_activated"
    STATUS_CHOICES = [
        (STATUS_SUBMITTED, "Submitted"),
        (STATUS_ID_VERIFICATION, "ID Verification"),
        (STATUS_DOCUMENT_VERIFICATION, "Document Verification"),
        (STATUS_UNDER_REVIEW, "Under Review"),
        (STATUS_WAITING_LIST, "Waiting List"),
        (STATUS_INFORMATION_REQUIRED, "Information Required"),
        (STATUS_RESPONSE_RECEIVED, "Information Received"),
        (STATUS_PAYMENT_PENDING, "Payment Pending"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_ACCOUNT_ACTIVATED, "Account Activated"),
    ]

    PAY_NOT_REQUIRED = "not_required"
    PAY_PENDING = "pending"
    PAY_PAID = "paid"
    PAY_FAILED = "failed"
    PAYMENT_STATUS_CHOICES = [
        (PAY_NOT_REQUIRED, "Free Admission"),
        (PAY_PENDING, "Payment Pending"),
        (PAY_PAID, "Paid"),
        (PAY_FAILED, "Payment Failed"),
    ]

    library = models.ForeignKey("accounts.Library", on_delete=models.CASCADE, related_name="member_applications")
    application_number = models.CharField(max_length=24, unique=True, db_index=True, blank=True)
    category = models.CharField(max_length=12, choices=CATEGORY_CHOICES, db_index=True)
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100, blank=True)
    date_of_birth = models.DateField()
    phone = models.CharField(max_length=10, validators=[_phone_validator], db_index=True)
    email = models.EmailField()
    photo = models.BinaryField()
    photo_mime_type = models.CharField(max_length=50, default="image/jpeg")
    id_type = models.CharField(max_length=16, choices=ID_TYPE_CHOICES)
    identity_document = models.BinaryField(null=True, blank=True)
    identity_document_mime_type = models.CharField(max_length=50)
    identity_document_name = models.CharField(max_length=180)
    identity_document_delete_after = models.DateTimeField(null=True, blank=True, db_index=True)
    identity_consent = models.BooleanField(default=False)
    department = models.ForeignKey(Department, on_delete=models.PROTECT, null=True, blank=True, related_name="member_applications")
    class_course = models.ForeignKey(Course, on_delete=models.PROTECT, null=True, blank=True, related_name="member_applications")
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default=STATUS_SUBMITTED, db_index=True)
    applicant_remarks = models.TextField(blank=True)
    internal_remarks = models.TextField(blank=True)
    information_request = models.TextField(blank=True)
    rejection_reason = models.TextField(blank=True)
    member = models.OneToOneField(Member, on_delete=models.SET_NULL, null=True, blank=True, related_name="application_record")
    reviewed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="reviewed_member_applications")
    approved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="approved_member_applications")
    submitted_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    activated_at = models.DateTimeField(null=True, blank=True)

    # One-time admission fee & Razorpay payment tracking
    admission_fee_amount = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("0.00"))
    payment_status = models.CharField(
        max_length=20,
        choices=PAYMENT_STATUS_CHOICES,
        default=PAY_NOT_REQUIRED,
        db_index=True,
    )
    payment_method = models.CharField(max_length=20, blank=True)
    payment_channel = models.CharField(max_length=24, blank=True)
    member_payment_enabled = models.BooleanField(default=False)
    gateway_order_id = models.CharField(max_length=120, blank=True, db_index=True)
    gateway_payment_id = models.CharField(max_length=120, blank=True, db_index=True)
    transaction_id = models.CharField(max_length=120, blank=True, db_index=True)
    receipt_number = models.CharField(max_length=60, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    payment_failure_reason = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-submitted_at"]
        indexes = [models.Index(fields=["library", "status", "submitted_at"], name="mapp_lib_status_sub_idx")]
        constraints = [
            models.UniqueConstraint(fields=["library", "email"], condition=~models.Q(status="rejected"), name="mapp_active_email_tenant_uniq"),
        ]

    def save(self, *args, **kwargs):
        self.email = (self.email or "").strip().lower()
        self.phone = "".join(ch for ch in (self.phone or "") if ch.isdigit())
        if not self.application_number:
            import secrets
            from django.utils import timezone
            self.application_number = f"DG-{timezone.localdate().year}-{secrets.token_hex(3).upper()}"
        if self.identity_document_delete_after is None:
            from datetime import timedelta
            self.identity_document_delete_after = timezone.now() + timedelta(days=180)
        super().save(*args, **kwargs)

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}".strip()

    def __str__(self):
        return f"{self.application_number} - {self.full_name}"


class MemberApplicationStatusHistory(models.Model):
    application = models.ForeignKey(MemberApplication, on_delete=models.PROTECT, related_name="status_history")
    previous_status = models.CharField(max_length=24, choices=MemberApplication.STATUS_CHOICES, blank=True)
    new_status = models.CharField(max_length=24, choices=MemberApplication.STATUS_CHOICES)
    changed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="member_application_status_changes")
    applicant_remarks = models.TextField(blank=True)
    internal_remarks = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at", "pk"]


class MemberApplicationResponse(models.Model):
    """Applicant replies and requested supporting files, stored with the application."""

    application = models.ForeignKey(
        MemberApplication,
        on_delete=models.CASCADE,
        related_name="responses",
    )
    message = models.TextField(blank=True)
    attachment = models.BinaryField(null=True, blank=True)
    attachment_name = models.CharField(max_length=180, blank=True)
    attachment_mime_type = models.CharField(max_length=50, blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["submitted_at", "pk"]

    def __str__(self):
        return f"Response for {self.application.application_number} at {self.submitted_at}"


class MemberApplicationDocumentAccessLog(models.Model):
    application = models.ForeignKey(MemberApplication, on_delete=models.PROTECT, related_name="document_access_logs")
    accessed_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="member_application_document_accesses")
    document_kind = models.CharField(max_length=20, choices=[("identity", "Identity Document"), ("photo", "Profile Photo"), ("response", "Applicant Response Attachment")])
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    accessed_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-accessed_at"]


# ==========================================================
# General Member Membership Renewal Requests
# ==========================================================

class MemberRenewalRequest(models.Model):
    """
    Renewal application for an existing General Member.
    Approval renews the existing Member record; it never creates a new Member.
    """

    STATUS_PENDING_PAYMENT = "pending_payment"
    STATUS_PENDING_APPROVAL = "pending_approval"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"

    STATUS_CHOICES = [
        (STATUS_PENDING_PAYMENT, "Pending Payment"),
        (STATUS_PENDING_APPROVAL, "Pending Admin Approval"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
    ]

    PAY_NOT_REQUIRED = "not_required"
    PAY_PENDING = "pending"
    PAY_SUBMITTED = "submitted"
    PAY_PAID = "paid"
    PAY_FAILED = "failed"

    PAYMENT_STATUS_CHOICES = [
        (PAY_NOT_REQUIRED, "No Fee Required"),
        (PAY_PENDING, "Awaiting Payment"),
        (PAY_SUBMITTED, "Payment Submitted (Verify Ref)"),
        (PAY_PAID, "Paid"),
        (PAY_FAILED, "Failed"),
    ]

    library = models.ForeignKey(
        "accounts.Library",
        on_delete=models.CASCADE,
        related_name="membership_renewal_requests",
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="renewal_requests",
    )

    request_code = models.CharField(
        max_length=24, unique=True, db_index=True, blank=True,
    )
    access_token = models.CharField(
        max_length=64, unique=True, db_index=True, blank=True,
    )

    fee_amount = models.DecimalField(
        max_digits=8, decimal_places=2, default=Decimal("0.00"),
    )
    monthly_fee_rate = models.DecimalField(
        max_digits=8, decimal_places=2, default=Decimal("0.00"),
    )
    billing_months = models.PositiveSmallIntegerField(default=1)
    validity_days = models.PositiveIntegerField(default=365)

    payment_status = models.CharField(
        max_length=20,
        choices=PAYMENT_STATUS_CHOICES,
        default=PAY_PENDING,
        db_index=True,
    )
    payment_method = models.CharField(max_length=20, blank=True)
    gateway_order_id = models.CharField(max_length=120, blank=True, db_index=True)
    gateway_payment_id = models.CharField(max_length=120, blank=True)
    payment_reference = models.CharField(max_length=120, blank=True)
    receipt_number = models.CharField(max_length=40, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    status = models.CharField(
        max_length=25,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING_PAYMENT,
        db_index=True,
    )
    reviewed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_membership_renewals",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)

    membership_card_email_sent = models.BooleanField(default=False)
    membership_card_email_sent_at = models.DateTimeField(null=True, blank=True)
    membership_card_email_error = models.TextField(blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Membership Renewal Request"
        verbose_name_plural = "Membership Renewal Requests"
        indexes = [
            models.Index(fields=["library", "status"]),
            models.Index(fields=["member", "status"]),
        ]

    def save(self, *args, **kwargs):
        if not self.request_code:
            while True:
                code = f"REN-{secrets.token_hex(4).upper()}"
                if not MemberRenewalRequest.objects.filter(request_code=code).exists():
                    self.request_code = code
                    break

        if not self.access_token:
            self.access_token = secrets.token_urlsafe(24)

        super().save(*args, **kwargs)

    @property
    def full_name(self):
        return self.member.full_name

    def __str__(self):
        return (
            f"{self.request_code} — {self.member.full_name} "
            f"({self.library.library_name})"
        )

