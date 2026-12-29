"""
portal/forms.py
===============
Forms for Teacher Classrooms, Study Material uploads, Book Pre-Booking,
and Portal password change.
"""

import os
import re
from urllib.parse import urlparse

from django import forms
from django.db.models import Q
from django.utils import timezone as dj_timezone
from core.security import ALLOWED_STUDY_MATERIAL_EXTENSIONS, BLOCKED_STUDY_MATERIAL_EXTENSIONS
from .models import (
    AssignmentSubmission,
    BookAcquisitionRequest,
    Classroom,
    ClassroomAnnouncement,
    ClassroomAttendanceRecord,
    ClassroomAttendanceSession,
    ClassroomQuestion,
    ClassroomResultAssessment,
    ClassroomSchedule,
    ClassroomSubject,
    ClearanceRequest,
    StudyMaterial,
)


def _validate_safe_attachment(f, max_bytes=15 * 1024 * 1024):
    if f is None:
        return None
    if f.size > max_bytes:
        raise forms.ValidationError("Uploaded file must be 15 MB or smaller.")
    ext = os.path.splitext(f.name or "")[1].lower()
    if ext in BLOCKED_STUDY_MATERIAL_EXTENSIONS or (ext and ext not in ALLOWED_STUDY_MATERIAL_EXTENSIONS):
        raise forms.ValidationError(
            "Unsupported file type. Allowed formats: PDF, DOC/DOCX, PPT/PPTX, XLS/XLSX, TXT, CSV, images, ZIP."
        )
    return f


MAX_MATERIAL_BYTES = 15 * 1024 * 1024  # 15 MB


class ClearanceRequestForm(forms.ModelForm):
    class Meta:
        model = ClearanceRequest
        fields = ["reason", "notes"]
        widgets = {
            "reason": forms.Select(attrs={"class": "form-control"}),
            "notes": forms.Textarea(attrs={"class": "form-control", "rows": 3, "maxlength": 500, "placeholder": "Additional context for the librarian (optional)"}),
        }

    def __init__(self, *args, member, **kwargs):
        super().__init__(*args, **kwargs)
        self.member = member
        role_reasons = {
            "student": (ClearanceRequest.REASON_GRADUATION, ClearanceRequest.REASON_TRANSFER, ClearanceRequest.REASON_OTHER),
            "teacher": (ClearanceRequest.REASON_RETIREMENT, ClearanceRequest.REASON_TRANSFER, ClearanceRequest.REASON_RESIGNATION, ClearanceRequest.REASON_OTHER),
            "general": (ClearanceRequest.REASON_MEMBERSHIP_END, ClearanceRequest.REASON_TRANSFER, ClearanceRequest.REASON_OTHER),
        }
        allowed = set(role_reasons.get(member.role, (ClearanceRequest.REASON_TRANSFER, ClearanceRequest.REASON_OTHER)))
        self.fields["reason"].choices = [choice for choice in ClearanceRequest.REASON_CHOICES if choice[0] in allowed]

    def clean_notes(self):
        notes = " ".join((self.cleaned_data.get("notes") or "").split())
        if len(notes) > 500:
            raise forms.ValidationError("Keep additional notes within 500 characters.")
        return notes


class BookAcquisitionRequestForm(forms.ModelForm):
    class Meta:
        model = BookAcquisitionRequest
        fields = ["title", "author", "isbn", "reason"]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control", "maxlength": 255, "required": True, "placeholder": "e.g. Clean Architecture"}),
            "author": forms.TextInput(attrs={"class": "form-control", "maxlength": 255, "placeholder": "Author or editor"}),
            "isbn": forms.TextInput(attrs={"class": "form-control", "maxlength": 20, "inputmode": "text", "placeholder": "ISBN-10 or ISBN-13"}),
            "reason": forms.Textarea(attrs={"class": "form-control", "rows": 3, "maxlength": 500, "required": True, "placeholder": "How will this book help you or the library?"}),
        }

    def __init__(self, *args, member, library, **kwargs):
        self.member = member
        self.library = library
        super().__init__(*args, **kwargs)
        self.fields["title"].required = True
        self.fields["reason"].required = True

    def clean_title(self):
        title = " ".join((self.cleaned_data.get("title") or "").split())
        if len(title) < 2:
            raise forms.ValidationError("Enter a book title with at least 2 characters.")
        if not re.search(r"[\w\u0980-\u09ff]", title):
            raise forms.ValidationError("Enter a valid book title.")
        return title

    def clean_author(self):
        author = " ".join((self.cleaned_data.get("author") or "").split())
        if author and not re.search(r"[\w\u0980-\u09ff]", author):
            raise forms.ValidationError("Enter a valid author name.")
        return author

    def clean_isbn(self):
        raw_isbn = (self.cleaned_data.get("isbn") or "").strip()
        if not raw_isbn:
            return ""
        isbn = re.sub(r"[\s-]", "", raw_isbn).upper()
        if re.fullmatch(r"\d{9}[\dX]", isbn):
            total = sum((10 - i) * (10 if char == "X" else int(char)) for i, char in enumerate(isbn))
            if total % 11:
                raise forms.ValidationError("Enter a valid ISBN-10 number.")
        elif re.fullmatch(r"\d{13}", isbn):
            total = sum(int(char) * (1 if i % 2 == 0 else 3) for i, char in enumerate(isbn[:12]))
            if (10 - total % 10) % 10 != int(isbn[-1]):
                raise forms.ValidationError("Enter a valid ISBN-13 number.")
        else:
            raise forms.ValidationError("ISBN must be a valid ISBN-10 or ISBN-13 number.")
        return isbn

    def clean_reason(self):
        reason = " ".join((self.cleaned_data.get("reason") or "").split())
        if len(reason) < 5:
            raise forms.ValidationError("Please explain why you are requesting this book (at least 5 characters).")
        if len(reason) > 500:
            raise forms.ValidationError("Keep the request reason within 500 characters.")
        return reason

    def clean(self):
        cleaned = super().clean()
        title = cleaned.get("title")
        isbn = cleaned.get("isbn")
        if title:
            active = BookAcquisitionRequest.objects.filter(
                library=self.library,
                member=self.member,
                status__in=(BookAcquisitionRequest.STATUS_PENDING, BookAcquisitionRequest.STATUS_APPROVED),
            )
            duplicate = active.filter(title__iexact=title)
            if isbn:
                duplicate = active.filter(Q(title__iexact=title) | Q(isbn=isbn))
            if duplicate.exists():
                raise forms.ValidationError("You already have an active request for this book. Check its status in your request history.")
        return cleaned


class ClassroomForm(forms.ModelForm):
    class Meta:
        model = Classroom
        fields = ["name", "section", "description"]
        labels = {
            "name": "Classroom Name",
            "section": "Section",
            "description": "Description",
        }
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. B.Sc. Computer Science — Sem 3"}),
            "section": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Section A / Batch 2026"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3, "placeholder": "Optional class notes or schedule…"}),
        }


class StudyMaterialForm(forms.ModelForm):
    upload_file = forms.FileField(
        required=False,
        label="Attach File (PDF, Doc, PPT, Image, Text — max 15 MB)",
        widget=forms.FileInput(attrs={"class": "form-control"}),
    )

    class Meta:
        model = StudyMaterial
        fields = [
            "title", "material_type", "subject", "description", "external_url",
            "publication_date", "deadline", "max_marks", "allow_resubmit",
        ]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Unit 2 Lecture Notes — Binary Trees"}),
            "material_type": forms.Select(attrs={"class": "form-control"}),
            "subject": forms.Select(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3, "placeholder": "Summary or instructions for students…"}),
            "external_url": forms.URLInput(attrs={"class": "form-control", "placeholder": "https://... (optional video or resource link)"}),
            "publication_date": forms.DateTimeInput(attrs={"class": "form-control", "type": "datetime-local"}),
            "deadline": forms.DateTimeInput(attrs={"class": "form-control", "type": "datetime-local"}),
            "max_marks": forms.NumberInput(attrs={"class": "form-control", "min": "0", "step": "0.5", "placeholder": "e.g. 20 (optional)"}),
        }

    def __init__(self, *args, classroom=None, allowed_subjects=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["subject"].required = False
        self.fields["publication_date"].required = False
        self.fields["deadline"].required = False
        self.fields["max_marks"].required = False
        self.fields["allow_resubmit"].required = False
        if allowed_subjects is not None:
            self.fields["subject"].queryset = allowed_subjects
        elif classroom is not None:
            self.fields["subject"].queryset = classroom.subjects.order_by("name")
        else:
            self.fields["subject"].queryset = ClassroomSubject.objects.none()

    def clean_upload_file(self):
        return _validate_safe_attachment(self.cleaned_data.get("upload_file"), MAX_MATERIAL_BYTES)

    def clean_external_url(self):
        url = (self.cleaned_data.get("external_url") or "").strip()
        if url:
            parsed = urlparse(url)
            if parsed.scheme.lower() not in ("http", "https"):
                raise forms.ValidationError("External URL must start with http:// or https://.")
        return url

    def clean(self):
        cleaned = super().clean()
        upload_file = cleaned.get("upload_file")
        external_url = (cleaned.get("external_url") or "").strip()
        material_type = cleaned.get("material_type")
        description = (cleaned.get("description") or "").strip()
        if material_type != StudyMaterial.TYPE_ASSIGNMENT and not upload_file and not external_url:
            raise forms.ValidationError("Please upload a study material file or provide an external resource URL.")
        if material_type == StudyMaterial.TYPE_ASSIGNMENT and not upload_file and not external_url and not description:
            raise forms.ValidationError("Provide assignment instructions/description or attach a file.")
        return cleaned


class ClassroomAnnouncementForm(forms.ModelForm):
    attachment_file = forms.FileField(
        required=False,
        label="Optional Attachment (PDF, Doc, Image — max 15 MB)",
        widget=forms.FileInput(attrs={"class": "form-control"}),
    )

    class Meta:
        model = ClassroomAnnouncement
        fields = ["title", "message", "status", "published_at", "is_pinned"]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control", "maxlength": 180, "placeholder": "e.g. Exam Schedule or Lab Update"}),
            "message": forms.Textarea(attrs={"class": "form-control", "rows": 3, "maxlength": 2000, "placeholder": "Share announcement or important notice with students…"}),
            "status": forms.Select(attrs={"class": "form-control"}),
            "published_at": forms.DateTimeInput(attrs={"class": "form-control", "type": "datetime-local"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["status"].required = False
        self.fields["published_at"].required = False
        self.fields["is_pinned"].required = False

    def clean_status(self):
        return self.cleaned_data.get("status") or ClassroomAnnouncement.STATUS_PUBLISHED

    def clean_attachment_file(self):
        return _validate_safe_attachment(self.cleaned_data.get("attachment_file"), MAX_MATERIAL_BYTES)

    def clean_title(self):
        title = " ".join((self.cleaned_data.get("title") or "").split())
        if len(title) < 2:
            raise forms.ValidationError("Enter an announcement title of at least 2 characters.")
        return title

    def clean_message(self):
        msg = " ".join((self.cleaned_data.get("message") or "").split())
        if len(msg) < 3:
            raise forms.ValidationError("Enter an announcement message.")
        return msg


class ClassroomQuestionForm(forms.ModelForm):
    attachment_file = forms.FileField(
        required=False,
        label="Optional Attachment (PDF, Doc, Image — max 15 MB)",
        widget=forms.FileInput(attrs={"class": "form-control"}),
    )

    class Meta:
        model = ClassroomQuestion
        fields = ["title", "subject", "question_text"]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control", "maxlength": 200, "placeholder": "Question topic / title (optional)"}),
            "subject": forms.Select(attrs={"class": "form-control"}),
            "question_text": forms.Textarea(attrs={"class": "form-control", "rows": 3, "maxlength": 1500, "placeholder": "Ask your teacher a question or start a discussion…"}),
        }

    def __init__(self, *args, classroom=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["title"].required = False
        self.fields["subject"].required = False
        if classroom is not None:
            self.fields["subject"].queryset = classroom.subjects.order_by("name")
        else:
            self.fields["subject"].queryset = ClassroomSubject.objects.none()

    def clean_attachment_file(self):
        return _validate_safe_attachment(self.cleaned_data.get("attachment_file"), MAX_MATERIAL_BYTES)

    def clean_question_text(self):
        q = " ".join((self.cleaned_data.get("question_text") or "").split())
        if len(q) < 3:
            raise forms.ValidationError("Please enter a clear question (at least 3 characters).")
        return q


class ClassroomScheduleForm(forms.ModelForm):
    class Meta:
        model = ClassroomSchedule
        fields = [
            "subject", "teacher", "class_mode", "class_date", "start_time", "end_time",
            "topic", "batch_label", "instructions",
            "location", "building_name", "room_number", "floor",
            "meeting_platform", "meeting_title", "meeting_link", "meeting_id", "meeting_passcode",
        ]
        widgets = {
            "subject": forms.Select(attrs={"class": "form-control"}),
            "teacher": forms.Select(attrs={"class": "form-control"}),
            "class_mode": forms.Select(attrs={"class": "form-control"}),
            "class_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}),
            "start_time": forms.TimeInput(attrs={"class": "form-control", "type": "time"}),
            "end_time": forms.TimeInput(attrs={"class": "form-control", "type": "time"}),
            "topic": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Algebra / Wave Optics (optional)"}),
            "batch_label": forms.TextInput(attrs={"class": "form-control", "placeholder": "Batch / Section (optional)"}),
            "instructions": forms.Textarea(attrs={"class": "form-control", "rows": 2, "placeholder": "Optional instructions for students…"}),
            "location": forms.TextInput(attrs={"class": "form-control", "placeholder": "Campus / Institution location"}),
            "building_name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Building name (optional)"}),
            "room_number": forms.TextInput(attrs={"class": "form-control", "placeholder": "Room / Classroom number"}),
            "floor": forms.TextInput(attrs={"class": "form-control", "placeholder": "Floor (optional)"}),
            "meeting_platform": forms.Select(attrs={"class": "form-control"}),
            "meeting_title": forms.TextInput(attrs={"class": "form-control", "placeholder": "Online session title"}),
            "meeting_link": forms.URLInput(attrs={"class": "form-control", "placeholder": "https://meet.google.com/... or https://zoom.us/..."}),
            "meeting_id": forms.TextInput(attrs={"class": "form-control", "placeholder": "Meeting ID (optional)"}),
            "meeting_passcode": forms.TextInput(attrs={"class": "form-control", "placeholder": "Passcode (optional)"}),
        }

    def __init__(self, *args, classroom=None, library=None, allowed_subjects=None, allowed_teachers=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._classroom = classroom
        self._library = library or (classroom.library if classroom is not None else None)
        self.fields["subject"].required = False
        self.fields["topic"].required = False
        self.fields["batch_label"].required = False
        self.fields["location"].required = False
        self.fields["meeting_platform"].required = False
        self.fields["meeting_title"].required = False
        if allowed_subjects is not None:
            self.fields["subject"].queryset = allowed_subjects
        elif classroom is not None:
            self.fields["subject"].queryset = classroom.subjects.order_by("name")
        else:
            self.fields["subject"].queryset = ClassroomSubject.objects.none()
        if allowed_teachers is not None:
            self.fields["teacher"].queryset = allowed_teachers

    def clean(self):
        from django.core.exceptions import ValidationError as DjangoValidationError
        from django.core.validators import URLValidator

        cleaned = super().clean()
        mode = cleaned.get("class_mode")
        class_date = cleaned.get("class_date")
        start_time = cleaned.get("start_time")
        end_time = cleaned.get("end_time")
        teacher = cleaned.get("teacher")
        subj = cleaned.get("subject")

        if start_time and end_time and end_time <= start_time:
            self.add_error("end_time", "End time must be after start time.")

        if mode == ClassroomSchedule.MODE_PHYSICAL:
            cleaned["meeting_platform"] = ""
            cleaned["meeting_title"] = ""
            cleaned["meeting_link"] = ""
            cleaned["meeting_id"] = ""
            cleaned["meeting_passcode"] = ""
            if not (cleaned.get("location") or "").strip():
                fallback_loc = (
                    (getattr(self._library, "name", "") or "").strip()
                    or "Main Campus"
                )
                cleaned["location"] = fallback_loc
            if not (cleaned.get("room_number") or "").strip():
                self.add_error("room_number", "Room / Classroom number is required for Physical Class.")
        elif mode == ClassroomSchedule.MODE_ONLINE:
            cleaned["location"] = ""
            cleaned["building_name"] = ""
            cleaned["room_number"] = ""
            cleaned["floor"] = ""
            if not (cleaned.get("meeting_platform") or "").strip():
                cleaned["meeting_platform"] = ClassroomSchedule.PLATFORM_GMEET
            if not (cleaned.get("meeting_title") or "").strip():
                subj_label = (
                    subj.name
                    if subj is not None
                    else (
                        (getattr(self._classroom, "subject", "") or "").strip()
                        or (getattr(self._classroom, "name", "") or "").strip()
                        or "Class"
                    )
                )
                cleaned["meeting_title"] = f"{subj_label} Live Class"
            link = (cleaned.get("meeting_link") or "").strip()
            if not link:
                self.add_error("meeting_link", "Meeting link is required for Online Class.")
            else:
                parsed = urlparse(link)
                if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
                    self.add_error("meeting_link", "Meeting link must be a valid URL starting with http:// or https://.")
                else:
                    try:
                        URLValidator(schemes=["http", "https"])(link)
                    except DjangoValidationError:
                        self.add_error("meeting_link", "Enter a valid Online Meeting URL.")
        else:
            self.add_error("class_mode", "Choose either Online Class or Physical Class.")

        current_status = getattr(self.instance, "status", ClassroomSchedule.STATUS_UPCOMING)
        if (
            current_status != ClassroomSchedule.STATUS_CANCELLED
            and class_date
            and start_time
            and end_time
            and end_time > start_time
        ):
            conflicts = ClassroomSchedule.check_conflicts(
                library=self._library,
                classroom=self._classroom,
                teacher=teacher,
                class_date=class_date,
                start_time=start_time,
                end_time=end_time,
                exclude_pk=getattr(self.instance, "pk", None),
            )
            tc = conflicts["teacher_conflict"]
            if tc is not None:
                self.add_error(
                    "teacher",
                    f'Conflicting schedule: {tc.teacher.full_name} already has a class in '
                    f'"{tc.classroom.name}" ({tc.start_time.strftime("%H:%M")}–{tc.end_time.strftime("%H:%M")}).',
                )
            cc = conflicts["classroom_conflict"]
            if cc is not None and self._classroom is not None:
                self.add_error(
                    "start_time",
                    f'Duplicate / overlapping schedule: "{self._classroom.name}" already has a class '
                    f'from {cc.start_time.strftime("%H:%M")} to {cc.end_time.strftime("%H:%M")} on {cc.class_date}.',
                )
        return cleaned


class ClassroomResultAssessmentForm(forms.Form):
    academic_session = forms.CharField(
        max_length=80,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. 2026–2027"}),
    )
    exam_name = forms.CharField(
        max_length=180,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Annual Examination 2026 / Semester 3 Result"}),
    )
    result_type = forms.ChoiceField(
        choices=ClassroomResultAssessment.RESULT_TYPE_CHOICES,
        widget=forms.Select(attrs={"class": "form-control"}),
    )
    custom_result_type = forms.CharField(
        required=False,
        max_length=60,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Custom result type name (optional)"}),
    )
    term_or_semester = forms.CharField(
        required=False,
        max_length=80,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Term 1 or Semester 3"}),
    )
    publication_date = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )


class AssignmentSubmissionForm(forms.Form):
    submission_file = forms.FileField(
        required=True,
        label="Upload Assignment File (PDF, Doc, PPT, Image, Text, ZIP — max 15 MB)",
        widget=forms.FileInput(attrs={"class": "form-control"}),
    )
    submission_note = forms.CharField(
        required=False,
        max_length=500,
        label="Notes (optional)",
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2, "maxlength": 500, "placeholder": "Optional notes for your teacher…"}),
    )

    def clean_submission_file(self):
        f = self.cleaned_data.get("submission_file")
        if f is None:
            raise forms.ValidationError("Please attach a file to submit this assignment.")
        return _validate_safe_attachment(f, MAX_MATERIAL_BYTES)

    def clean_submission_note(self):
        return " ".join((self.cleaned_data.get("submission_note") or "").split())


class ClassroomAttendanceSessionForm(forms.Form):
    attendance_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    subject = forms.ModelChoiceField(
        queryset=ClassroomSubject.objects.none(),
        required=False,
        empty_label="General / All Classroom Subjects",
        widget=forms.Select(attrs={"class": "form-control"}),
    )
    batch_label = forms.CharField(
        required=False,
        max_length=60,
        label="Batch / Section",
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Section A / Batch 2026"}),
    )
    academic_session = forms.CharField(
        required=False,
        max_length=80,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. 2026–2027"}),
    )
    session_label = forms.CharField(
        required=False,
        max_length=60,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Regular / Period 1 / Slot"}),
    )
    notes = forms.CharField(
        required=False,
        max_length=500,
        label="Topic(s)",
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Linked Lists, Recursion (comma-separated for multiple topics)…"}),
    )
    actual_start_time = forms.TimeField(
        required=False,
        label="Actual Start Time",
        widget=forms.TimeInput(attrs={"class": "form-control", "type": "time"}),
    )
    actual_end_time = forms.TimeField(
        required=False,
        label="Actual End Time",
        widget=forms.TimeInput(attrs={"class": "form-control", "type": "time"}),
    )
    class_status = forms.ChoiceField(
        required=False,
        initial=ClassroomAttendanceSession.CLASS_STATUS_CONDUCTED,
        choices=[
            (ClassroomAttendanceSession.CLASS_STATUS_CONDUCTED, "Conducted"),
            (ClassroomAttendanceSession.CLASS_STATUS_NOT_CONDUCTED, "Not Conducted"),
            (ClassroomAttendanceSession.CLASS_STATUS_CANCELLED, "Cancelled"),
        ],
        widget=forms.Select(attrs={"class": "form-control"}),
    )

    def __init__(self, *args, classroom=None, allowed_subjects=None, is_full_manager=True, **kwargs):
        super().__init__(*args, **kwargs)
        self._classroom = classroom
        self._is_full_manager = bool(is_full_manager)
        if not self.initial.get("attendance_date"):
            self.fields["attendance_date"].initial = dj_timezone.localdate()
        if not self.initial.get("session_label"):
            self.fields["session_label"].initial = ClassroomAttendanceSession.DEFAULT_SESSION_LABEL
        if classroom is not None:
            subj_qs = allowed_subjects if allowed_subjects is not None else ClassroomSubject.objects.filter(classroom=classroom)
            self.fields["subject"].queryset = subj_qs.order_by("name")
            if not self._is_full_manager:
                self.fields["subject"].required = True
                self.fields["subject"].empty_label = None

    def clean_academic_session(self):
        return " ".join((self.cleaned_data.get("academic_session") or "").split())

    def clean_session_label(self):
        val = " ".join((self.cleaned_data.get("session_label") or "").split())
        return val or ClassroomAttendanceSession.DEFAULT_SESSION_LABEL

    def clean_class_status(self):
        val = (self.cleaned_data.get("class_status") or "").strip()
        return val or ClassroomAttendanceSession.CLASS_STATUS_CONDUCTED

    def clean(self):
        cleaned = super().clean()
        st = cleaned.get("actual_start_time")
        et = cleaned.get("actual_end_time")
        if st and et and et <= st:
            self.add_error("actual_end_time", "Actual end time must be after actual start time.")
        return cleaned

    def clean_notes(self):
        return " ".join((self.cleaned_data.get("notes") or "").split())
