"""
portal/models.py
================
Models for Student, Teacher, and Rural/Urban Library Member portals:
  - Classroom & ClassroomEnrollment (Institution teachers & students)
  - StudyMaterial (Notes & study materials uploaded by teachers for classrooms)
  - BookPreBooking (Pre-bookings by Institution students and Rural/Urban members)
  - PortalNotification (In-app notification feed for pre-bookings, classrooms, materials)
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils.crypto import get_random_string

from accounts.models import Library


class Classroom(models.Model):
    """Virtual classroom created by an Institution teacher and populated with students."""

    library = models.ForeignKey(
        Library,
        on_delete=models.CASCADE,
        related_name="classrooms",
    )
    teacher = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="teaching_classrooms",
    )
    name = models.CharField(max_length=160)
    subject = models.CharField(max_length=120, blank=True)
    section = models.CharField(max_length=60, blank=True)
    description = models.TextField(blank=True)
    class_code = models.CharField(max_length=20, unique=True, blank=True, db_index=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Classroom"
        verbose_name_plural = "Classrooms"

    def save(self, *args, **kwargs):
        if not self.class_code:
            while True:
                code = f"CLS-{get_random_string(6).upper()}"
                if not Classroom.objects.filter(class_code=code).exists():
                    self.class_code = code
                    break
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} ({self.class_code})"

    @property
    def student_count(self) -> int:
        return self.enrollments.count()

    @property
    def material_count(self) -> int:
        return self.materials.count()


class ClassroomEnrollment(models.Model):
    """Associates an Institution Student with a Teacher's Classroom."""

    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name="enrollments",
    )
    student = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="classroom_enrollments",
    )
    enrolled_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("classroom", "student")]
        ordering = ["student__first_name", "student__last_name"]
        verbose_name = "Classroom Enrollment"
        verbose_name_plural = "Classroom Enrollments"

    def __str__(self):
        return f"{self.student.full_name} → {self.classroom.name}"


class StudyMaterial(models.Model):
    """Notes, assignments, syllabus, and reference materials uploaded by a Teacher."""

    TYPE_NOTE = "note"
    TYPE_ASSIGNMENT = "assignment"
    TYPE_SYLLABUS = "syllabus"
    TYPE_REFERENCE = "reference"
    TYPE_LINK = "link"

    MATERIAL_TYPE_CHOICES = [
        (TYPE_NOTE, "Lecture Note"),
        (TYPE_ASSIGNMENT, "Assignment"),
        (TYPE_SYLLABUS, "Syllabus"),
        (TYPE_REFERENCE, "Reference Material"),
        (TYPE_LINK, "External Link"),
    ]

    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name="materials",
    )
    teacher = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="uploaded_materials",
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    material_type = models.CharField(
        max_length=20,
        choices=MATERIAL_TYPE_CHOICES,
        default=TYPE_NOTE,
    )
    file_data = models.BinaryField(null=True, blank=True)
    file_name = models.CharField(max_length=255, blank=True)
    file_mime_type = models.CharField(max_length=120, blank=True)
    file_size = models.PositiveIntegerField(default=0)
    external_url = models.URLField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Study Material"
        verbose_name_plural = "Study Materials"

    def __str__(self):
        return f"{self.title} ({self.classroom.name})"

    @property
    def has_file(self) -> bool:
        return bool(self.file_data and len(bytes(self.file_data)) > 0)


class BookPreBooking(models.Model):
    """Pre-booking / reservation request placed by a Student or Library Member."""

    STATUS_PENDING = "pending"
    STATUS_READY = "ready"
    STATUS_FULFILLED = "fulfilled"
    STATUS_CANCELLED = "cancelled"
    STATUS_EXPIRED = "expired"

    STATUS_CHOICES = [
        (STATUS_PENDING, "Waiting in Queue"),
        (STATUS_READY, "Ready for Pickup"),
        (STATUS_FULFILLED, "Fulfilled"),
        (STATUS_CANCELLED, "Cancelled"),
        (STATUS_EXPIRED, "Expired"),
    ]

    library = models.ForeignKey(
        Library,
        on_delete=models.CASCADE,
        related_name="book_prebookings",
    )
    book = models.ForeignKey(
        "books.Book",
        on_delete=models.CASCADE,
        related_name="prebookings",
    )
    book_copy = models.ForeignKey(
        "books.BookCopy",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="prebookings",
    )
    member = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="book_prebookings",
    )
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
        db_index=True,
    )
    notes = models.TextField(blank=True)
    notified_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]
        verbose_name = "Book Pre-Booking"
        verbose_name_plural = "Book Pre-Bookings"
        indexes = [
            models.Index(fields=["library", "book", "status"]),
            models.Index(fields=["member", "status"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["library", "book", "member"],
                condition=models.Q(status__in=["pending", "ready"]),
                name="uniq_active_prebooking_member_book",
            ),
        ]

    def __str__(self):
        return f"{self.member.full_name} → {self.book.title} ({self.status})"


class QRIssueDesk(models.Model):
    """Per-library two-stage physical-copy QR issue session."""

    library = models.OneToOneField(Library, on_delete=models.CASCADE, related_name="qr_issue_desk")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    challenge_token = models.CharField(max_length=120, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    pending_booking = models.ForeignKey(
        BookPreBooking, null=True, blank=True, on_delete=models.SET_NULL, related_name="qr_issue_sessions",
    )
    pending_copy = models.ForeignKey(
        "books.BookCopy", null=True, blank=True, on_delete=models.SET_NULL, related_name="qr_issue_sessions",
    )
    last_transaction = models.ForeignKey(
        "transactions.Transaction", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="qr_issue_desks",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["library", "expires_at"])]


class PortalNotification(models.Model):
    """In-app notification delivered inside Student, Teacher, and Member portals."""

    TYPE_PREBOOKING_READY = "prebooking_ready"
    TYPE_PREBOOKING_CONFIRMED = "prebooking_confirmed"
    TYPE_CLASSROOM_ADDED = "classroom_added"
    TYPE_STUDY_MATERIAL = "study_material"
    TYPE_GENERAL = "general"

    NOTIF_TYPE_CHOICES = [
        (TYPE_PREBOOKING_READY, "Pre-Booked Book Ready"),
        (TYPE_PREBOOKING_CONFIRMED, "Pre-Booking Confirmed"),
        (TYPE_CLASSROOM_ADDED, "Classroom Added"),
        (TYPE_STUDY_MATERIAL, "New Study Material"),
        (TYPE_GENERAL, "General"),
    ]

    library = models.ForeignKey(
        Library,
        on_delete=models.CASCADE,
        related_name="portal_notifications",
    )
    member = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="portal_notifications",
    )
    title = models.CharField(max_length=180)
    message = models.TextField()
    notif_type = models.CharField(
        max_length=30,
        choices=NOTIF_TYPE_CHOICES,
        default=TYPE_GENERAL,
    )
    related_book = models.ForeignKey(
        "books.Book",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="portal_notifications",
    )
    link_url = models.CharField(max_length=255, blank=True)
    is_read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Portal Notification"
        verbose_name_plural = "Portal Notifications"


class ClearanceRequest(models.Model):
    """Self-service library clearance request submitted by a member from the Portal."""

    REASON_GRADUATION  = "graduation"
    REASON_RETIREMENT  = "retirement"
    REASON_TRANSFER    = "transfer"
    REASON_RESIGNATION = "resignation"
    REASON_MEMBERSHIP_END = "membership_end"
    REASON_OTHER       = "other"

    REASON_CHOICES = [
        (REASON_GRADUATION,  "Course Completion / Graduation"),
        (REASON_RETIREMENT,  "Retirement"),
        (REASON_TRANSFER,    "Transfer"),
        (REASON_RESIGNATION, "Resignation"),
        (REASON_MEMBERSHIP_END, "End of Membership"),
        (REASON_OTHER,       "Other"),
    ]

    STATUS_PENDING  = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = [
        (STATUS_PENDING,  "Pending Review"),
        (STATUS_APPROVED, "Approved / Cleared"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    library = models.ForeignKey(
        Library,
        on_delete=models.CASCADE,
        related_name="clearance_requests",
    )
    member = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="clearance_requests",
    )
    reason      = models.CharField(max_length=24, choices=REASON_CHOICES, default=REASON_OTHER)
    notes       = models.TextField(blank=True)
    status      = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    admin_note  = models.TextField(blank=True)
    created_at  = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"ClearanceRequest: {self.member.full_name} ({self.get_status_display()})"


class ClearanceRequestAudit(models.Model):
    """Append-only lifecycle history for member clearance requests."""

    clearance_request = models.ForeignKey(
        ClearanceRequest,
        on_delete=models.CASCADE,
        related_name="audit_entries",
    )
    from_status = models.CharField(max_length=20, blank=True)
    to_status = models.CharField(max_length=20)
    reason = models.TextField(blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="clearance_request_audits",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at", "pk"]

    def __str__(self):
        return f"Clearance request {self.clearance_request_id}: {self.from_status or 'new'} -> {self.to_status}"


class BookReview(models.Model):
    """Member rating (1-5) and review for a library book."""

    library = models.ForeignKey(
        Library,
        on_delete=models.CASCADE,
        related_name="book_reviews",
    )
    book = models.ForeignKey(
        "books.Book",
        on_delete=models.CASCADE,
        related_name="reviews",
    )
    member = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="book_reviews",
    )
    rating      = models.PositiveSmallIntegerField(default=5)
    review_text = models.TextField(blank=True)
    created_at  = models.DateTimeField(auto_now_add=True)
    updated_at  = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("book", "member")]
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.book.title} — {self.rating}★ by {self.member.full_name}"


class BookAcquisitionRequest(models.Model):
    """New book purchase / suggestion request submitted from Member Portal."""

    STATUS_PENDING  = "pending"
    STATUS_APPROVED = "approved"
    STATUS_ORDERED  = "ordered"
    STATUS_REJECTED = "rejected"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = [
        (STATUS_PENDING,  "Pending Review"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_ORDERED,  "Ordered / Added"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    library = models.ForeignKey(
        Library,
        on_delete=models.CASCADE,
        related_name="acquisition_requests",
    )
    member = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="acquisition_requests",
    )
    title      = models.CharField(max_length=255)
    author     = models.CharField(max_length=255, blank=True)
    isbn       = models.CharField(max_length=20, blank=True)
    reason     = models.TextField(blank=True)
    status     = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    admin_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.member.member_id}: {self.title}"
