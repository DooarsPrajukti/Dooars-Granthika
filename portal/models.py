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
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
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
    # Per-classroom Student Access Control toggles (existing material view/download stay unchanged)
    allow_submit_assignments = models.BooleanField(default=True)
    allow_ask_questions = models.BooleanField(default=True)
    allow_view_announcements = models.BooleanField(default=True)
    allow_view_classmates = models.BooleanField(default=True)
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

    def has_teacher(self, member) -> bool:
        if member is None:
            return False
        if self.teacher_id == member.pk:
            return True
        return self.teacher_assignments.filter(teacher=member).exists()


class ClassroomSubject(models.Model):
    """Academic subject configured inside a Classroom (supports multiple subjects per class)."""

    library = models.ForeignKey(
        Library,
        on_delete=models.CASCADE,
        related_name="classroom_subjects",
    )
    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name="subjects",
    )
    name = models.CharField(max_length=120)
    code = models.CharField(max_length=30, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("classroom", "name")]
        ordering = ["name"]
        verbose_name = "Classroom Subject"
        verbose_name_plural = "Classroom Subjects"

    def __str__(self):
        return f"{self.name} ({self.classroom.class_code})"


class ClassroomTopic(models.Model):
    """Canonical reusable Topic inside a Classroom (optionally linked to a Subject) to prevent spelling duplicates."""

    library = models.ForeignKey(
        Library,
        on_delete=models.CASCADE,
        related_name="classroom_topics",
    )
    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name="topics",
    )
    subject = models.ForeignKey(
        ClassroomSubject,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="topics",
    )
    name = models.CharField(max_length=150)
    normalized_name = models.CharField(max_length=150, db_index=True)
    created_by = models.ForeignKey(
        "members.Member",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="classroom_topics_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["classroom", "subject", "normalized_name"],
                condition=models.Q(subject__isnull=False),
                name="uniq_classroom_subject_topic_norm",
            ),
            models.UniqueConstraint(
                fields=["classroom", "normalized_name"],
                condition=models.Q(subject__isnull=True),
                name="uniq_classroom_general_topic_norm",
            ),
        ]
        verbose_name = "Classroom Topic"
        verbose_name_plural = "Classroom Topics"

    def save(self, *args, **kwargs):
        clean = " ".join((self.name or "").split())[:150]
        self.name = clean
        self.normalized_name = clean.lower()
        if not self.library_id and self.classroom_id and self.classroom:
            self.library_id = self.classroom.library_id
        super().save(*args, **kwargs)

    def __str__(self):
        subj = f"{self.subject.name} · " if self.subject else ""
        return f"{subj}{self.name} ({self.classroom.class_code})"


class ClassroomTeacherAssignment(models.Model):
    """Associates a Teacher with a Classroom and optionally a specific ClassroomSubject."""

    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name="teacher_assignments",
    )
    teacher = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="classroom_teaching_assignments",
    )
    subject = models.ForeignKey(
        ClassroomSubject,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="teacher_assignments",
    )
    is_class_teacher = models.BooleanField(default=False)
    assigned_by = models.ForeignKey(
        "members.Member",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="classroom_teacher_assignments_created",
    )
    assigned_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("classroom", "teacher", "subject")]
        constraints = [
            models.UniqueConstraint(
                fields=["classroom", "teacher"],
                condition=models.Q(subject__isnull=True),
                name="uniq_classroom_teacher_unscoped_assignment",
            ),
        ]
        ordering = ["teacher__first_name", "subject__name"]
        verbose_name = "Classroom Teacher Assignment"
        verbose_name_plural = "Classroom Teacher Assignments"

    def __str__(self):
        subj = self.subject.name if self.subject else "All / Class Teacher"
        return f"{self.teacher.full_name} → {self.classroom.name} ({subj})"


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
        null=True,
        blank=True,
        related_name="uploaded_materials",
    )
    subject = models.ForeignKey(
        ClassroomSubject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="materials",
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
    publication_date = models.DateTimeField(null=True, blank=True)
    deadline = models.DateTimeField(null=True, blank=True)
    max_marks = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    allow_resubmit = models.BooleanField(default=True)
    created_by_admin = models.BooleanField(default=False)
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

    @property
    def uploaded_by_display(self) -> str:
        if self.teacher:
            return self.teacher.full_name
        if self.created_by_admin:
            return "Library / Institution Admin"
        return self.classroom.teacher.full_name


class ClassroomAnnouncement(models.Model):
    """Announcement / notice posted for a specific Classroom (supports Draft/Publish & Pinning)."""

    STATUS_DRAFT = "draft"
    STATUS_PUBLISHED = "published"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "Draft"),
        (STATUS_PUBLISHED, "Published"),
    ]

    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name="announcements",
    )
    author = models.ForeignKey(
        "members.Member",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="classroom_announcements",
    )
    title = models.CharField(max_length=180)
    message = models.TextField()
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_PUBLISHED, db_index=True)
    published_at = models.DateTimeField(null=True, blank=True)
    is_pinned = models.BooleanField(default=False, db_index=True)
    attachment_data = models.BinaryField(null=True, blank=True)
    attachment_name = models.CharField(max_length=255, blank=True)
    attachment_mime = models.CharField(max_length=120, blank=True)
    attachment_size = models.PositiveIntegerField(default=0)
    created_by_admin = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_pinned", "-published_at", "-created_at"]
        verbose_name = "Classroom Announcement"
        verbose_name_plural = "Classroom Announcements"

    def __str__(self):
        return f"{self.classroom.class_code}: {self.title}"

    @property
    def has_attachment(self) -> bool:
        return bool(self.attachment_data and len(bytes(self.attachment_data)) > 0)


class ClassroomQuestion(models.Model):
    """Discussion / Question asked by an enrolled Student in a Classroom."""

    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name="questions",
    )
    student = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="classroom_questions",
    )
    subject = models.ForeignKey(
        ClassroomSubject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="discussions",
    )
    title = models.CharField(max_length=200, blank=True)
    question_text = models.TextField()
    file_data = models.BinaryField(null=True, blank=True)
    file_name = models.CharField(max_length=255, blank=True)
    file_mime_type = models.CharField(max_length=120, blank=True)
    file_size = models.PositiveIntegerField(default=0)
    is_pinned = models.BooleanField(default=False, db_index=True)
    is_hidden = models.BooleanField(default=False, db_index=True)
    teacher_reply = models.TextField(blank=True)
    replied_by = models.ForeignKey(
        "members.Member",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="answered_classroom_questions",
    )
    replied_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_pinned", "-created_at"]
        verbose_name = "Classroom Question"
        verbose_name_plural = "Classroom Questions"

    def __str__(self):
        return f"{self.student.member_id} @ {self.classroom.class_code}"

    @property
    def has_file(self) -> bool:
        return bool(self.file_data and len(bytes(self.file_data)) > 0)


class ClassroomDiscussionComment(models.Model):
    """Reply / comment on a Classroom discussion thread."""

    question = models.ForeignKey(
        ClassroomQuestion,
        on_delete=models.CASCADE,
        related_name="comments",
    )
    author = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="classroom_discussion_comments",
    )
    comment_text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        verbose_name = "Classroom Discussion Comment"
        verbose_name_plural = "Classroom Discussion Comments"


class AssignmentSubmission(models.Model):
    """File submission uploaded by an enrolled Student for a Classroom Assignment."""

    STATUS_SUBMITTED = "submitted"
    STATUS_UNDER_REVIEW = "under_review"
    STATUS_EVALUATED = "evaluated"
    STATUS_CHOICES = [
        (STATUS_SUBMITTED, "Submitted"),
        (STATUS_UNDER_REVIEW, "Under Review"),
        (STATUS_EVALUATED, "Evaluated"),
    ]

    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name="assignment_submissions",
    )
    material = models.ForeignKey(
        StudyMaterial,
        on_delete=models.CASCADE,
        related_name="submissions",
    )
    student = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="assignment_submissions",
    )
    submission_note = models.TextField(blank=True)
    file_data = models.BinaryField(null=True, blank=True)
    file_name = models.CharField(max_length=255, blank=True)
    file_mime_type = models.CharField(max_length=120, blank=True)
    file_size = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_SUBMITTED)
    marks_obtained = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    teacher_feedback = models.TextField(blank=True)
    evaluated_by = models.ForeignKey(
        "members.Member",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="evaluated_submissions",
    )
    evaluated_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("material", "student")]
        ordering = ["-updated_at"]
        verbose_name = "Assignment Submission"
        verbose_name_plural = "Assignment Submissions"

    def __str__(self):
        return f"{self.student.member_id} → {self.material.title}"

    @property
    def has_file(self) -> bool:
        return bool(self.file_data and len(bytes(self.file_data)) > 0)


class ClassroomSchedule(models.Model):
    """Class schedule supporting distinct Online Class and Physical Class modes."""

    MODE_ONLINE = "online"
    MODE_PHYSICAL = "physical"
    MODE_CHOICES = [
        (MODE_ONLINE, "Online Class"),
        (MODE_PHYSICAL, "Physical Class"),
    ]

    PLATFORM_GMEET = "google_meet"
    PLATFORM_ZOOM = "zoom"
    PLATFORM_TEAMS = "microsoft_teams"
    PLATFORM_OTHER = "other"
    PLATFORM_CHOICES = [
        (PLATFORM_GMEET, "Google Meet"),
        (PLATFORM_ZOOM, "Zoom"),
        (PLATFORM_TEAMS, "Microsoft Teams"),
        (PLATFORM_OTHER, "Other"),
    ]

    STATUS_UPCOMING = "upcoming"
    STATUS_ONGOING = "ongoing"
    STATUS_CONDUCTED = "conducted"
    STATUS_COMPLETED = "completed"
    STATUS_CANCELLED = "cancelled"
    STATUS_NOT_CONDUCTED = "not_conducted"
    STATUS_RESCHEDULED = "rescheduled"
    STATUS_CHOICES = [
        (STATUS_UPCOMING, "Scheduled"),
        (STATUS_ONGOING, "Ongoing"),
        (STATUS_CONDUCTED, "Conducted"),
        (STATUS_COMPLETED, "Completed"),
        (STATUS_CANCELLED, "Cancelled"),
        (STATUS_NOT_CONDUCTED, "Not Conducted"),
        (STATUS_RESCHEDULED, "Rescheduled"),
    ]

    library = models.ForeignKey(Library, on_delete=models.CASCADE, related_name="classroom_schedules")
    classroom = models.ForeignKey(Classroom, on_delete=models.CASCADE, related_name="schedules")
    subject = models.ForeignKey(
        ClassroomSubject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="schedules",
    )
    subject_name = models.CharField(max_length=120, blank=True)
    teacher = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="classroom_schedules",
    )
    class_mode = models.CharField(max_length=16, choices=MODE_CHOICES, db_index=True)
    class_date = models.DateField(db_index=True)
    start_time = models.TimeField()
    end_time = models.TimeField()
    topic = models.CharField(max_length=250, blank=True)
    batch_label = models.CharField(max_length=60, blank=True)
    instructions = models.TextField(blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_UPCOMING, db_index=True)
    rescheduled_from = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="rescheduled_children",
    )

    # Physical Class fields
    location = models.CharField(max_length=200, blank=True)
    building_name = models.CharField(max_length=120, blank=True)
    room_number = models.CharField(max_length=60, blank=True)
    floor = models.CharField(max_length=40, blank=True)

    # Online Class fields
    meeting_platform = models.CharField(max_length=30, choices=PLATFORM_CHOICES, blank=True)
    meeting_title = models.CharField(max_length=180, blank=True)
    meeting_link = models.URLField(blank=True)
    meeting_id = models.CharField(max_length=100, blank=True)
    meeting_passcode = models.CharField(max_length=100, blank=True)

    created_by_admin = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["class_date", "start_time"]
        verbose_name = "Classroom Schedule"
        verbose_name_plural = "Classroom Schedules"

    @classmethod
    def check_conflicts(cls, *, library, classroom, teacher, class_date, start_time, end_time, exclude_pk=None):
        """
        Return {"teacher_conflict": obj|None, "classroom_conflict": obj|None}
        for active (non-cancelled) overlapping schedules on the same date.
        """
        result = {"teacher_conflict": None, "classroom_conflict": None}
        if not (class_date and start_time and end_time and end_time > start_time):
            return result
        active_qs = cls.objects.exclude(
            status__in=[cls.STATUS_CANCELLED, cls.STATUS_NOT_CONDUCTED, cls.STATUS_RESCHEDULED]
        )
        if exclude_pk:
            active_qs = active_qs.exclude(pk=exclude_pk)
        overlap = models.Q(start_time__lt=end_time, end_time__gt=start_time)
        if library and teacher:
            result["teacher_conflict"] = (
                active_qs.filter(library=library, teacher=teacher, class_date=class_date)
                .filter(overlap)
                .select_related("classroom")
                .first()
            )
        if classroom:
            result["classroom_conflict"] = (
                active_qs.filter(classroom=classroom, class_date=class_date)
                .filter(overlap)
                .select_related("teacher")
                .first()
            )
        return result

    def clean(self):
        from urllib.parse import urlparse
        from django.core.exceptions import ValidationError
        from django.core.validators import URLValidator

        if self.end_time and self.start_time and self.end_time <= self.start_time:
            raise ValidationError({"end_time": "End time must be after start time."})

        if self.class_mode == self.MODE_PHYSICAL:
            # Physical class must never carry online meeting fields
            self.meeting_platform = ""
            self.meeting_title = ""
            self.meeting_link = ""
            self.meeting_id = ""
            self.meeting_passcode = ""
            if not (self.location or "").strip():
                raise ValidationError({"location": "Campus / Institution location is required for Physical Class."})
            if not (self.room_number or "").strip():
                raise ValidationError({"room_number": "Room / Classroom number is required for Physical Class."})
        elif self.class_mode == self.MODE_ONLINE:
            self.location = ""
            self.building_name = ""
            self.room_number = ""
            self.floor = ""
            if not (self.meeting_platform or "").strip():
                raise ValidationError({"meeting_platform": "Online meeting platform is required for Online Class."})
            if not (self.meeting_title or "").strip():
                raise ValidationError({"meeting_title": "Meeting title is required for Online Class."})
            link = (self.meeting_link or "").strip()
            if not link:
                raise ValidationError({"meeting_link": "Meeting link is required for Online Class."})
            parsed = urlparse(link)
            if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
                raise ValidationError({"meeting_link": "Enter a valid meeting link starting with http:// or https://."})
            URLValidator(schemes=["http", "https"])(link)

        if (
            self.status not in (self.STATUS_CANCELLED, self.STATUS_NOT_CONDUCTED, self.STATUS_RESCHEDULED)
            and self.class_date
            and self.start_time
            and self.end_time
        ):
            conflicts = ClassroomSchedule.check_conflicts(
                library=getattr(self, "library", None),
                classroom=getattr(self, "classroom", None),
                teacher=getattr(self, "teacher", None),
                class_date=self.class_date,
                start_time=self.start_time,
                end_time=self.end_time,
                exclude_pk=self.pk,
            )
            tc = conflicts["teacher_conflict"]
            if tc is not None:
                raise ValidationError({
                    "teacher": (
                        f'Conflicting schedule: {tc.teacher.full_name} already has a class in '
                        f'"{tc.classroom.name}" from {tc.start_time.strftime("%H:%M")} to {tc.end_time.strftime("%H:%M")} on {tc.class_date}.'
                    )
                })
            cc = conflicts["classroom_conflict"]
            if cc is not None:
                raise ValidationError({
                    "start_time": (
                        f'Duplicate / overlapping schedule: "{self.classroom.name}" already has a class '
                        f'from {cc.start_time.strftime("%H:%M")} to {cc.end_time.strftime("%H:%M")} on {cc.class_date}.'
                    )
                })

    def save(self, *args, **kwargs):
        if self.class_mode == self.MODE_PHYSICAL:
            self.meeting_platform = ""
            self.meeting_title = ""
            self.meeting_link = ""
            self.meeting_id = ""
            self.meeting_passcode = ""
        if not (self.batch_label or "").strip() and self.classroom_id and self.classroom:
            self.batch_label = (self.classroom.section or "")[:60]
        super().save(*args, **kwargs)

    @property
    def display_subject(self) -> str:
        return self.subject.name if self.subject else (self.subject_name or self.classroom.subject or "General")

    @property
    def display_batch(self) -> str:
        return (self.batch_label or (self.classroom.section if self.classroom_id else "") or "").strip()

    @property
    def linked_attendance_session(self):
        try:
            return self.attendance_session
        except ClassroomAttendanceSession.DoesNotExist:
            return None

    @property
    def attendance_status_code(self) -> str:
        if self.status in (self.STATUS_CANCELLED, self.STATUS_NOT_CONDUCTED):
            return ClassroomAttendanceSession.ATTENDANCE_STATUS_NOT_APPLICABLE
        sess = self.linked_attendance_session
        if sess is not None:
            return sess.attendance_status
        return ClassroomAttendanceSession.ATTENDANCE_STATUS_PENDING

    @property
    def attendance_status_display(self) -> str:
        return dict(ClassroomAttendanceSession.ATTENDANCE_STATUS_CHOICES).get(
            self.attendance_status_code, "Pending"
        )

    @property
    def effective_status(self) -> str:
        from django.utils import timezone as _tz

        if self.status in (
            self.STATUS_CANCELLED,
            self.STATUS_NOT_CONDUCTED,
            self.STATUS_RESCHEDULED,
            self.STATUS_CONDUCTED,
            self.STATUS_COMPLETED,
        ):
            return self.status
        try:
            from transactions.models import _get_library_tz
            tz = _get_library_tz(self.library)
        except Exception:
            tz = _tz.get_current_timezone()
        now_local = _tz.localtime(_tz.now(), tz)
        today_local = now_local.date()
        now_time = now_local.time()
        if self.class_date < today_local:
            return self.STATUS_COMPLETED
        if self.class_date > today_local:
            return self.STATUS_UPCOMING
        if now_time < self.start_time:
            return self.STATUS_UPCOMING
        if self.start_time <= now_time <= self.end_time:
            return self.STATUS_ONGOING
        return self.STATUS_COMPLETED

    @property
    def class_status_label(self) -> str:
        if self.status in (self.STATUS_CONDUCTED, self.STATUS_COMPLETED):
            return "Conducted"
        if self.status == self.STATUS_CANCELLED:
            return "Cancelled"
        if self.status == self.STATUS_NOT_CONDUCTED:
            return "Not Conducted"
        if self.status == self.STATUS_RESCHEDULED:
            return "Rescheduled"
        return "Scheduled"

    @property
    def effective_status_display(self) -> str:
        return dict(self.STATUS_CHOICES).get(self.effective_status, "Scheduled")


class ClassroomResultAssessment(models.Model):
    """Academic Assessment / Result container for a Classroom (Draft -> Published)."""

    STATUS_DRAFT = "draft"
    STATUS_PUBLISHED = "published"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "Draft"),
        (STATUS_PUBLISHED, "Published"),
    ]

    RESULT_TYPE_CHOICES = [
        ("periodic_assessment", "Periodic Assessment"),
        ("unit_assessment", "Unit Assessment"),
        ("term_result", "Term Result"),
        ("half_yearly_result", "Half-Yearly Result"),
        ("annual_result", "Annual Result"),
        ("internal_assessment", "Internal Assessment"),
        ("semester_result", "Semester Result"),
        ("practical_assessment", "Practical Assessment"),
        ("final_academic_result", "Final Academic Result"),
        ("custom", "Custom Assessment"),
    ]

    library = models.ForeignKey(Library, on_delete=models.CASCADE, related_name="classroom_result_assessments")
    classroom = models.ForeignKey(Classroom, on_delete=models.CASCADE, related_name="result_assessments")
    created_by_member = models.ForeignKey(
        "members.Member",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_result_assessments",
    )
    academic_session = models.CharField(max_length=80)
    exam_name = models.CharField(max_length=180)
    result_type = models.CharField(max_length=60, default="term_result")
    term_or_semester = models.CharField(max_length=80, blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True)
    publication_date = models.DateField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-publication_date", "-created_at"]
        verbose_name = "Classroom Result Assessment"
        verbose_name_plural = "Classroom Result Assessments"

    def __str__(self):
        return f"{self.exam_name} ({self.academic_session}) — {self.classroom.name}"

    @property
    def result_type_label(self) -> str:
        mapping = dict(self.RESULT_TYPE_CHOICES)
        return mapping.get(self.result_type, self.result_type.replace("_", " ").title())


class ClassroomResultSubject(models.Model):
    """Subject-wise max & passing marks configuration for an Assessment."""

    assessment = models.ForeignKey(
        ClassroomResultAssessment,
        on_delete=models.CASCADE,
        related_name="subjects",
    )
    classroom_subject = models.ForeignKey(
        ClassroomSubject,
        on_delete=models.CASCADE,
        related_name="result_subjects",
    )
    max_marks = models.DecimalField(max_digits=6, decimal_places=2)
    passing_marks = models.DecimalField(max_digits=6, decimal_places=2)

    class Meta:
        unique_together = [("assessment", "classroom_subject")]
        ordering = ["classroom_subject__name"]
        verbose_name = "Result Subject Config"
        verbose_name_plural = "Result Subject Configs"


class ClassroomResultMark(models.Model):
    """Per-student, per-subject mark entry (blank marks stay None, never coerced to 0)."""

    assessment = models.ForeignKey(
        ClassroomResultAssessment,
        on_delete=models.CASCADE,
        related_name="marks",
    )
    result_subject = models.ForeignKey(
        ClassroomResultSubject,
        on_delete=models.CASCADE,
        related_name="marks",
    )
    student = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="classroom_result_marks",
    )
    marks_obtained = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    remarks = models.CharField(max_length=200, blank=True)
    updated_by = models.ForeignKey(
        "members.Member",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="entered_result_marks",
    )
    updated_by_label = models.CharField(max_length=150, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("assessment", "result_subject", "student")]
        ordering = ["student__roll_number", "student__first_name", "result_subject__classroom_subject__name"]
        verbose_name = "Classroom Result Mark"
        verbose_name_plural = "Classroom Result Marks"


class ClassroomResultAuditLog(models.Model):
    """Immutable audit trail for Result creation, Excel upload, manual correction, and publish."""

    assessment = models.ForeignKey(
        ClassroomResultAssessment,
        on_delete=models.CASCADE,
        related_name="audit_logs",
    )
    actor_member = models.ForeignKey(
        "members.Member",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="result_audit_logs",
    )
    actor_label = models.CharField(max_length=150)
    action = models.CharField(max_length=40)
    summary = models.TextField()
    details_json = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Classroom Result Audit Log"
        verbose_name_plural = "Classroom Result Audit Logs"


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


class ClassroomAttendanceSession(models.Model):
    """Attendance register session for a classroom on a specific date and optional subject."""

    DEFAULT_SESSION_LABEL = "Regular"

    SOURCE_SCHEDULED = "scheduled"
    SOURCE_MANUAL = "manual"
    SOURCE_CHOICES = [
        (SOURCE_SCHEDULED, "Scheduled"),
        (SOURCE_MANUAL, "Manual"),
    ]

    CLASS_STATUS_SCHEDULED = "scheduled"
    CLASS_STATUS_CONDUCTED = "conducted"
    CLASS_STATUS_CANCELLED = "cancelled"
    CLASS_STATUS_NOT_CONDUCTED = "not_conducted"
    CLASS_STATUS_RESCHEDULED = "rescheduled"
    CLASS_STATUS_CHOICES = [
        (CLASS_STATUS_SCHEDULED, "Scheduled"),
        (CLASS_STATUS_CONDUCTED, "Conducted"),
        (CLASS_STATUS_CANCELLED, "Cancelled"),
        (CLASS_STATUS_NOT_CONDUCTED, "Not Conducted"),
        (CLASS_STATUS_RESCHEDULED, "Rescheduled"),
    ]

    ATTENDANCE_STATUS_PENDING = "pending"
    ATTENDANCE_STATUS_COMPLETED = "completed"
    ATTENDANCE_STATUS_NOT_APPLICABLE = "not_applicable"
    ATTENDANCE_STATUS_CHOICES = [
        (ATTENDANCE_STATUS_PENDING, "Pending"),
        (ATTENDANCE_STATUS_COMPLETED, "Completed"),
        (ATTENDANCE_STATUS_NOT_APPLICABLE, "Not Applicable"),
    ]

    library = models.ForeignKey(
        Library,
        on_delete=models.CASCADE,
        related_name="classroom_attendance_sessions",
    )
    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name="attendance_sessions",
    )
    schedule = models.OneToOneField(
        ClassroomSchedule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attendance_session",
    )
    subject = models.ForeignKey(
        ClassroomSubject,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attendance_sessions",
    )
    subject_name = models.CharField(max_length=120, blank=True)
    batch_label = models.CharField(max_length=60, blank=True)
    taken_by = models.ForeignKey(
        "members.Member",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attendance_sessions_taken",
    )
    academic_session = models.CharField(max_length=80, blank=True, default="")
    attendance_date = models.DateField(db_index=True)
    session_label = models.CharField(max_length=60, default=DEFAULT_SESSION_LABEL)
    source = models.CharField(max_length=16, choices=SOURCE_CHOICES, default=SOURCE_MANUAL, db_index=True)
    class_status = models.CharField(
        max_length=20,
        choices=CLASS_STATUS_CHOICES,
        default=CLASS_STATUS_CONDUCTED,
        db_index=True,
    )
    attendance_status = models.CharField(
        max_length=20,
        choices=ATTENDANCE_STATUS_CHOICES,
        default=ATTENDANCE_STATUS_COMPLETED,
        db_index=True,
    )
    topics_json = models.JSONField(default=list, blank=True)
    notes = models.TextField(blank=True)
    scheduled_start_time = models.TimeField(null=True, blank=True)
    scheduled_end_time = models.TimeField(null=True, blank=True)
    actual_start_time = models.TimeField(null=True, blank=True)
    actual_end_time = models.TimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-attendance_date", "-updated_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=("classroom", "attendance_date", "session_label"),
                condition=Q(schedule__isnull=True, subject__isnull=True),
                name="uniq_cls_att_sess_no_subj",
            ),
            models.UniqueConstraint(
                fields=("classroom", "attendance_date", "subject", "session_label"),
                condition=Q(schedule__isnull=True, subject__isnull=False),
                name="uniq_cls_att_sess_with_subj",
            ),
        ]
        indexes = [
            models.Index(fields=("library", "classroom", "attendance_date")),
            models.Index(fields=("library", "classroom", "class_status", "attendance_status")),
        ]

    @property
    def display_subject(self) -> str:
        if self.subject_id and self.subject:
            return self.subject.name
        return (self.subject_name or (self.classroom.subject if self.classroom_id else "") or "General").strip()

    @property
    def display_batch(self) -> str:
        return (self.batch_label or (self.classroom.section if self.classroom_id else "") or "").strip()

    @property
    def is_countable(self) -> bool:
        return (
            self.class_status == self.CLASS_STATUS_CONDUCTED
            and self.attendance_status == self.ATTENDANCE_STATUS_COMPLETED
        )

    @property
    def topic_list(self) -> list[str]:
        seen = set()
        topics = []
        raw_items = list(self.topics_json or [])
        if self.notes:
            raw_items.extend([part.strip() for part in str(self.notes).replace("\n", ",").split(",")])
        for item in raw_items:
            clean = " ".join(str(item or "").split())
            if clean and clean.lower() not in seen:
                seen.add(clean.lower())
                topics.append(clean)
        return topics

    @property
    def display_topics(self) -> str:
        return ", ".join(self.topic_list)

    def clean(self):
        self.session_label = (self.session_label or "").strip() or self.DEFAULT_SESSION_LABEL
        if self.classroom_id and self.library_id and self.classroom.library_id != self.library_id:
            raise ValidationError("Attendance session classroom must belong to the same institution.")
        if self.subject_id and self.classroom_id and self.subject.classroom_id != self.classroom_id:
            raise ValidationError("Selected subject does not belong to this classroom.")
        if self.schedule_id and self.classroom_id and self.schedule.classroom_id != self.classroom_id:
            raise ValidationError("Linked schedule does not belong to this classroom.")
        if self.actual_start_time and self.actual_end_time and self.actual_end_time <= self.actual_start_time:
            raise ValidationError("Actual end time must be after actual start time.")

    def save(self, *args, **kwargs):
        self.session_label = (self.session_label or "").strip() or self.DEFAULT_SESSION_LABEL
        if self.subject_id and not self.subject_name:
            self.subject_name = self.subject.name
        elif self.classroom_id and not self.subject_name:
            self.subject_name = self.classroom.subject or ""
        if not (self.batch_label or "").strip() and self.classroom_id and self.classroom:
            self.batch_label = (self.classroom.section or "")[:60]
        if self.topics_json and not (self.notes or "").strip():
            self.notes = ", ".join(str(x).strip() for x in self.topics_json if str(x).strip())
        elif (self.notes or "").strip() and not self.topics_json:
            self.topics_json = [p.strip() for p in str(self.notes).replace("\n", ",").split(",") if p.strip()]
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.classroom.name} · {self.attendance_date} · {self.display_subject} ({self.session_label})"


class ClassroomAttendanceRecord(models.Model):
    """Per-student attendance entry belonging to one ClassroomAttendanceSession."""

    STATUS_PRESENT = "present"
    STATUS_ABSENT = "absent"

    STATUS_CHOICES = [
        (STATUS_PRESENT, "Present"),
        (STATUS_ABSENT, "Absent"),
    ]

    library = models.ForeignKey(
        Library,
        on_delete=models.CASCADE,
        related_name="classroom_attendance_records",
    )
    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name="attendance_records",
    )
    session = models.ForeignKey(
        ClassroomAttendanceSession,
        on_delete=models.CASCADE,
        related_name="records",
    )
    student = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="classroom_attendance_records",
    )
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PRESENT, db_index=True)
    remarks = models.CharField(max_length=250, blank=True)
    marked_by = models.ForeignKey(
        "members.Member",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attendance_records_marked",
    )
    marked_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("session", "student")]
        ordering = ["-session__attendance_date", "student__roll_number", "student__first_name", "student__last_name"]
        indexes = [
            models.Index(fields=("library", "classroom", "student", "status")),
        ]

    def clean(self):
        if self.session_id and self.classroom_id and self.session.classroom_id != self.classroom_id:
            raise ValidationError("Attendance record session must belong to the same classroom.")
        if self.classroom_id and self.library_id and self.classroom.library_id != self.library_id:
            raise ValidationError("Attendance record classroom must belong to the same institution.")
        if self.student_id:
            if self.student.role != "student":
                raise ValidationError("Attendance can only be recorded for student members.")
            if self.library_id and self.student.owner_id != self.library.user_id:
                raise ValidationError("Student must belong to the same institution.")

    def __str__(self):
        return f"{self.student.member_id} · {self.session.attendance_date} · {self.get_status_display()}"


class ClassroomAttendanceHistory(models.Model):
    """Audit trail for every attendance status/remarks creation or correction."""

    ACTION_CREATED = "created"
    ACTION_UPDATED = "updated"
    ACTION_CHOICES = [
        (ACTION_CREATED, "Created"),
        (ACTION_UPDATED, "Updated"),
    ]

    library = models.ForeignKey(
        Library,
        on_delete=models.CASCADE,
        related_name="classroom_attendance_histories",
    )
    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        related_name="attendance_histories",
    )
    session = models.ForeignKey(
        ClassroomAttendanceSession,
        on_delete=models.CASCADE,
        related_name="history_entries",
    )
    record = models.ForeignKey(
        ClassroomAttendanceRecord,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="history_entries",
    )
    student = models.ForeignKey(
        "members.Member",
        on_delete=models.CASCADE,
        related_name="attendance_history_entries",
    )
    action = models.CharField(max_length=16, choices=ACTION_CHOICES, default=ACTION_CREATED)
    old_status = models.CharField(max_length=16, blank=True)
    new_status = models.CharField(max_length=16)
    old_remarks = models.CharField(max_length=250, blank=True)
    new_remarks = models.CharField(max_length=250, blank=True)
    changed_by = models.ForeignKey(
        "members.Member",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attendance_changes_made",
    )
    changed_by_label = models.CharField(max_length=160, blank=True)
    changed_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-changed_at", "-pk"]
        indexes = [
            models.Index(fields=("library", "classroom", "changed_at")),
        ]

    def __str__(self):
        return f"{self.student.member_id} · {self.old_status or 'None'} → {self.new_status}"


class ClassroomAttendancePolicy(models.Model):
    """Configurable minimum attendance threshold per Institution, Classroom, or Subject."""

    library = models.ForeignKey(
        Library,
        on_delete=models.CASCADE,
        related_name="classroom_attendance_policies",
    )
    classroom = models.ForeignKey(
        Classroom,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="attendance_policies",
    )
    subject = models.ForeignKey(
        ClassroomSubject,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="attendance_policies",
    )
    minimum_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=75)
    updated_by = models.ForeignKey(
        "members.Member",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attendance_policies_updated",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("library",),
                condition=Q(classroom__isnull=True, subject__isnull=True),
                name="uniq_att_policy_inst_default",
            ),
            models.UniqueConstraint(
                fields=("library", "classroom"),
                condition=Q(classroom__isnull=False, subject__isnull=True),
                name="uniq_att_policy_cls_default",
            ),
            models.UniqueConstraint(
                fields=("library", "classroom", "subject"),
                condition=Q(classroom__isnull=False, subject__isnull=False),
                name="uniq_att_policy_subj",
            ),
        ]

    def clean(self):
        if self.minimum_percentage is None or self.minimum_percentage < 0 or self.minimum_percentage > 100:
            raise ValidationError("Minimum attendance percentage must be between 0 and 100.")
        if self.classroom_id and self.library_id and self.classroom.library_id != self.library_id:
            raise ValidationError("Policy classroom must belong to the same institution.")
        if self.subject_id and self.classroom_id and self.subject.classroom_id != self.classroom_id:
            raise ValidationError("Policy subject must belong to the selected classroom.")

    def __str__(self):
        scope = self.subject.name if self.subject_id else (self.classroom.name if self.classroom_id else "Institution Overall")
        return f"{scope} Min Attendance: {self.minimum_percentage}%"
