"""
members/forms.py
────────────────
Forms for the members app.

Key features
────────────
• MemberForm  – handles select-or-create for Department, Course,
                AcademicYear and Semester; owner-scoped querysets.
• DepartmentForm, CourseForm, AcademicYearForm, SemesterForm – simple
  CRUD forms with owner-scoped uniqueness validation.

Photo handling
──────────────
Because Member.photo is now a BinaryField (not an ImageField), photos are
NOT handled by Django's form/model machinery automatically.  Instead:

  • The form exposes a plain `photo_upload` FileField (accepts image/*).
  • `clean_photo_upload` validates size and MIME type.
  • `save_with_create` / `_BaseMemberForm.save_with_create` reads the raw
    bytes and writes them to member.photo / member.photo_mime_type.
  • To clear an existing photo, a separate `clear_photo` BooleanField is
    provided (replaces the ClearableFileInput behaviour from ImageField).

Role-specific forms (StudentMemberForm, TeacherMemberForm, GeneralMemberForm)
are defined at the bottom of this file (previously a separate role_forms.py).
"""

import io
from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q

from .models import Member, Department, Course, AcademicYear, Semester


# ──────────────────────────────────────────────────────────────────────────────
# Shared widget helpers
# ──────────────────────────────────────────────────────────────────────────────

def _text(placeholder="", **kw):
    return forms.TextInput(attrs={"class": "form-control", "placeholder": placeholder, **kw})


def _select(**kw):
    return forms.Select(attrs={"class": "form-control", **kw})


def _textarea(placeholder="", rows=3, **kw):
    return forms.Textarea(attrs={"class": "form-control", "rows": rows, "placeholder": placeholder, **kw})


def _number(placeholder="", **kw):
    return forms.NumberInput(attrs={"class": "form-control", "placeholder": placeholder, **kw})


def _email(placeholder="", **kw):
    return forms.EmailInput(attrs={"class": "form-control", "placeholder": placeholder, **kw})


def _validate_library_member_email(user, email: str, instance=None) -> str:
    """
    Enforce single-account-per-email within a single library (across Student,
    Teacher, and General Member roles), while allowing the same email across
    different libraries.
    """
    clean = (email or "").strip().lower()
    qs = Member.objects.filter(owner=user).filter(
        Q(email__iexact=clean) | Q(user__email__iexact=clean)
    )
    if instance is not None and getattr(instance, "pk", None):
        qs = qs.exclude(pk=instance.pk)
    existing = qs.first()
    if existing is not None:
        raise ValidationError(
            f"This email is already registered to a {existing.get_role_display()} "
            f"({existing.member_id}) in your library. A Teacher and a Student (or two accounts) "
            f"cannot share the same email in one library."
        )
    lib_emails = {
        (getattr(user, "email", "") or "").strip().lower(),
        (getattr(getattr(user, "library", None), "institute_email", "") or "").strip().lower(),
    }
    if clean in {e for e in lib_emails if e}:
        raise ValidationError("This email is already used by your library administrator account.")
    return clean


def _date(**kw):
    return forms.DateInput(attrs={"class": "form-control", "type": "date", **kw})


def _file(**kw):
    return forms.FileInput(attrs={"class": "form-control", "accept": "image/*", **kw})


# ──────────────────────────────────────────────────────────────────────────────
# Photo compression helper
# ──────────────────────────────────────────────────────────────────────────────

def _compress_photo(upload_file, max_size=(400, 400), quality=85):
    """
    Validate and resize an uploaded image file using Pillow (never trusting client MIME).
    Returns (jpeg_bytes, "image/jpeg") or raises forms.ValidationError.
    """
    try:
        upload_file.seek(0)
    except Exception:
        pass

    from PIL import Image, UnidentifiedImageError
    try:
        img = Image.open(upload_file)
        img.load()
        if (img.format or "").upper() not in ("JPEG", "PNG", "WEBP"):
            raise forms.ValidationError("Photo must be a JPG, PNG, or WebP image.")
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        img.thumbnail(max_size, Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue(), "image/jpeg"
    except forms.ValidationError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise forms.ValidationError("Uploaded file is not a valid image.")
    except Exception:
        raise forms.ValidationError("Uploaded photo could not be processed safely.")


_EDITABLE_MEMBER_STATUSES = [
    ("active", "Active"),
    ("inactive", "Inactive"),
    ("passout", "Pass Out"),
]

_TEACHER_EDITABLE_STATUSES = [
    ("active", "Active"),
    ("inactive", "Inactive"),
    ("retired", "Retired"),
]


def allowed_member_status_transitions(current_status: str, *, role: str = "student") -> list[tuple[str, str]]:
    """Return allowed target status choices when editing an existing member."""
    if role == "teacher":
        pool = _TEACHER_EDITABLE_STATUSES
    elif role == "general":
        pool = []
    else:
        pool = _EDITABLE_MEMBER_STATUSES

    return [(val, label) for val, label in pool if val != current_status]


class _MemberStatusPolicyMixin:
    """
    Enforce member lifecycle rules on forms:
      - Creating a member allows only 'active'.
      - Editing a member allows leaving status unchanged ('') or changing to
        another valid status (excluding the member's current status).
      - Teachers and students may use Pass Out; general members are managed by
        clearance and renewal instead.
    """

    def _effective_role(self) -> str:
        role = getattr(self, "MEMBER_ROLE", "") or ""
        if role:
            return role
        if self.instance and self.instance.pk:
            return self.instance.role or "student"
        return "student"

    def _configure_status_policy(self):
        if self.instance and self.instance.pk:
            self._original_status = self.instance.status or "active"
            self._original_status_label = self.instance.get_status_display()
        else:
            self._original_status = None
            self._original_status_label = "Active"

        field = self.fields.get("status")
        if field is None:
            return
        field.required = False
        if self._original_status is None:
            field.choices = [("active", "Active")]
            field.initial = "active"
        else:
            transitions = allowed_member_status_transitions(
                self._original_status, role=self._effective_role()
            )
            field.choices = [("", f"{self._original_status_label} (Current — leave unchanged)")] + transitions
            field.initial = ""

    def clean_status(self):
        val = (self.cleaned_data.get("status") or "").strip()
        if self._original_status is None:
            if not val:
                return "active"
            if val != "active":
                raise ValidationError(
                    "New members can only be added with Active status. Edit the member later to change status."
                )
            return "active"
        if not val:
            return self._original_status
        role = self._effective_role()

        if role == "general" and val != self._original_status:
            raise ValidationError(
                "General Member status is managed through clearance and membership renewal."
            )

        if role != "teacher" and val == "retired":
            raise ValidationError("Only Teachers / Faculty can be marked Retired.")
        return val


# ══════════════════════════════════════════════════════════════════════════════
# MemberForm  (legacy / generic — kept for backward compatibility)
# ══════════════════════════════════════════════════════════════════════════════

class MemberForm(_MemberStatusPolicyMixin, forms.ModelForm):
    """
    Generic member create / edit form (non-role-specific).

    Extra (non-model) fields
    ─────────────────────────
    new_department  – free-text; creates a Department on the fly if set.
    new_course      – free-text; creates a Course on the fly if set.
    new_year        – free-text; creates an AcademicYear on the fly if set.
    new_semester    – free-text; creates a Semester on the fly if set.
    photo_upload    – FileField for uploading a new photo (stored as blob).
    clear_photo     – BooleanField to remove the existing photo.

    These are processed in save_with_create().
    """

    # ── Extra "create" fields ─────────────────────────────────────────────────
    new_department = forms.CharField(
        required=False,
        widget=_text("e.g. Computer Science"),
        label="Create new department",
    )
    new_course = forms.CharField(
        required=False,
        widget=_text("e.g. B.Sc. Honours"),
        label="Create new course",
    )
    new_year = forms.CharField(
        required=False,
        widget=_text("e.g. 3rd Year"),
        label="Create new academic year",
    )
    new_semester = forms.CharField(
        required=False,
        widget=_text("e.g. Semester 5"),
        label="Create new semester",
    )

    # ── Photo fields (blob-based) ─────────────────────────────────────────────
    photo_upload = forms.FileField(
        required=False,
        widget=_file(),
        label="Photo",
        help_text="Upload a JPG, PNG, GIF or WebP image (max 5 MB).",
    )
    clear_photo = forms.BooleanField(
        required=False,
        initial=False,
        label="Remove existing photo",
    )

    class Meta:
        model = Member
        # photo and photo_mime_type are intentionally excluded from Meta.fields
        # — they are handled manually via photo_upload / clear_photo above.
        fields = [
            "role",
            "first_name", "last_name", "email", "phone",
            "alternate_phone", "guardian_phone",
            "date_of_birth", "gender", "address",
            "department",
            "course",
            "year", "semester",
            "roll_number", "admission_year", "status",
            "specialization", "academic_notes",
        ]
        widgets = {
            "role":            _select(),
            "first_name":      _text("Enter first name"),
            "last_name":       _text("Enter last name"),
            "email":           forms.EmailInput(attrs={"class": "form-control", "placeholder": "Enter email address"}),
            "phone":           _text("10-digit number", maxlength="10"),
            "alternate_phone": _text("Optional alternate 10-digit number", maxlength="10"),
            "guardian_phone":  _text("Parent / guardian 10-digit number", maxlength="10"),
            "date_of_birth":   forms.DateInput(attrs={"class": "form-control", "type": "date"}),
            "gender":          _select(),
            "address":         _textarea("Enter address"),
            "department":      _select(),
            "course":          _select(),
            "year":            _select(),
            "semester":        _select(),
            "roll_number":     _text("e.g. CS2024001"),
            "admission_year":  _number("e.g. 2024", min="2000", max="2100"),
            "status":          _select(),
            "specialization":  _text("e.g. Machine Learning, Finance…"),
            "academic_notes":  _textarea("Any additional academic information…", rows=2),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

        if user:
            self.fields["department"].queryset = (
                Department.objects.filter(owner=user).order_by("name")
            )
            self.fields["course"].queryset = (
                Course.objects.filter(owner=user).order_by("name")
            )
            self.fields["year"].queryset = (
                AcademicYear.objects.filter(owner=user).order_by("order", "name")
            )
            self.fields["semester"].queryset = (
                Semester.objects.filter(owner=user).order_by("order", "name")
            )
        else:
            for f in ("department", "course", "year", "semester"):
                self.fields[f].queryset = self.fields[f].queryset.none()

        # All FK fields optional
        for f in ("department", "course", "year", "semester"):
            self.fields[f].required = False

        self._configure_status_policy()

    # ── Field-level validation ────────────────────────────────────────────────

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if not self.user:
            raise ValidationError("User context required for validation.")
        return _validate_library_member_email(self.user, email, instance=self.instance)

    def _validate_phone(self, field_name):
        phone = self.cleaned_data.get(field_name)
        if phone:
            if not phone.isdigit():
                raise ValidationError("Phone number must contain only digits.")
            if len(phone) != 10:
                raise ValidationError("Phone number must be exactly 10 digits.")
        return phone

    def clean_phone(self):
        return self._validate_phone("phone")

    def clean_photo_upload(self):
        """Validate uploaded photo size and MIME type."""
        photo = self.cleaned_data.get("photo_upload")
        if photo:
            if hasattr(photo, "size") and photo.size > 5 * 1024 * 1024:
                raise ValidationError("Photo size must be less than 5 MB.")
            valid_types = ["image/jpeg", "image/png", "image/gif", "image/webp"]
            if hasattr(photo, "content_type") and photo.content_type not in valid_types:
                raise ValidationError("Only JPG, PNG, GIF or WebP images are allowed.")
            # Rewind so save_with_create / _compress_photo can read from the start
            try:
                photo.seek(0)
            except Exception:
                pass
        return photo

    def clean(self):
        cleaned = super().clean()
        # Cross-field ownership check for FK fields
        for field, Model in (
            ("department", Department),
            ("course", Course),
            ("year", AcademicYear),
            ("semester", Semester),
        ):
            obj = cleaned.get(field)
            if obj and self.user and obj.owner != self.user:
                raise ValidationError(f"Invalid {field} selection.")
        return cleaned

    # ── Convenience save helper ───────────────────────────────────────────────

    def save_with_create(self, commit=True):
        """
        Extended save:
        - Resolves Department / Course / AcademicYear / Semester via
          select-or-create.
        - Handles photo blob: compresses + stores bytes, or clears on request.
        """
        if not self.user:
            raise ValueError("Cannot call save_with_create without a user.")

        member = super().save(commit=False)
        member.owner = self.user

        # ── Resolve Department FK ─────────────────────────────────────────────
        dept = self.cleaned_data.get("department")
        new_dept_name = (self.cleaned_data.get("new_department") or "").strip()
        if not dept and new_dept_name:
            dept = Department.objects.filter(
                owner=self.user, name__iexact=new_dept_name
            ).first()
            if not dept:
                base_code = new_dept_name[:16].upper().replace(" ", "_") or "DEPT"
                code = base_code[:20]
                suffix = 1
                while Department.objects.filter(owner=self.user, code=code).exists():
                    code = f"{base_code[:15]}_{suffix}"
                    suffix += 1
                dept = Department.objects.create(
                    owner=self.user,
                    name=new_dept_name,
                    code=code,
                )
        member.department = dept

        # ── Resolve Course ────────────────────────────────────────────────────
        course = self.cleaned_data.get("course")
        new_course_name = (self.cleaned_data.get("new_course") or "").strip()
        if not course and new_course_name:
            course = Course.objects.filter(
                owner=self.user, name__iexact=new_course_name
            ).first()
            if not course:
                base_code = new_course_name[:16].upper().replace(" ", "_") or "CRS"
                code = base_code[:20]
                suffix = 1
                while Course.objects.filter(owner=self.user, code=code).exists():
                    code = f"{base_code[:15]}_{suffix}"
                    suffix += 1
                course = Course.objects.create(
                    owner=self.user,
                    name=new_course_name,
                    code=code,
                    duration=3,
                )
        member.course = course

        # ── Resolve AcademicYear ──────────────────────────────────────────────
        year = self.cleaned_data.get("year")
        new_year_name = (self.cleaned_data.get("new_year") or "").strip()
        if not year and new_year_name:
            year = AcademicYear.objects.filter(
                owner=self.user, name__iexact=new_year_name
            ).first()
            if not year:
                year = AcademicYear.objects.create(
                    owner=self.user, name=new_year_name,
                )
        member.year = year

        # ── Resolve Semester ──────────────────────────────────────────────────
        semester = self.cleaned_data.get("semester")
        new_semester_name = (self.cleaned_data.get("new_semester") or "").strip()
        if not semester and new_semester_name:
            semester = Semester.objects.filter(
                owner=self.user, name__iexact=new_semester_name
            ).first()
            if not semester:
                semester = Semester.objects.create(
                    owner=self.user, name=new_semester_name,
                )
        member.semester = semester

        # ── Handle photo blob ─────────────────────────────────────────────────
        photo_changed = False
        if self.cleaned_data.get("clear_photo"):
            member.photo = None
            member.photo_mime_type = ""
            photo_changed = True
        else:
            photo_file = self.cleaned_data.get("photo_upload")
            if photo_file:
                photo_bytes, mime = _compress_photo(photo_file)
                member.photo = photo_bytes
                member.photo_mime_type = mime
                photo_changed = True

        if commit:
            member.save()
            # BinaryField has editable=False by default — Django's UPDATE
            # omits it. Force-write photo columns whenever they changed.
            if photo_changed and member.pk:
                Member.objects.filter(pk=member.pk).update(
                    photo=member.photo,
                    photo_mime_type=member.photo_mime_type,
                )
        return member


# ──────────────────────────────────────────────────────────────────────────────
# Department form
# ──────────────────────────────────────────────────────────────────────────────

class DepartmentForm(forms.ModelForm):
    class Meta:
        model = Department
        fields = ["name", "code", "description"]
        widgets = {
            "name":        _text("Enter department name"),
            "code":        _text("Enter department code"),
            "description": _textarea("Enter description (optional)"),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_code(self):
        code = self.cleaned_data.get("code")
        if not self.user:
            raise ValidationError("User context required for validation.")
        qs = Department.objects.filter(owner=self.user, code=code)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError(
                "A department with this code already exists in your library."
            )
        return code


# ──────────────────────────────────────────────────────────────────────────────
# Course form
# ──────────────────────────────────────────────────────────────────────────────

class CourseForm(forms.ModelForm):
    class Meta:
        model = Course
        fields = ["name", "code", "duration", "description"]
        widgets = {
            "name":        _text("Enter course name"),
            "code":        _text("Enter course code"),
            "duration":    _number("Duration in years", min="1", max="10"),
            "description": _textarea("Enter description (optional)"),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_code(self):
        code = self.cleaned_data.get("code")
        if not self.user:
            raise ValidationError("User context required for validation.")
        qs = Course.objects.filter(owner=self.user, code=code)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError(
                "A course with this code already exists in your library."
            )
        return code


# ──────────────────────────────────────────────────────────────────────────────
# AcademicYear form
# ──────────────────────────────────────────────────────────────────────────────

class AcademicYearForm(forms.ModelForm):
    class Meta:
        model = AcademicYear
        fields = ["name", "order"]
        widgets = {
            "name":  _text('e.g. "1st Year"'),
            "order": _number("Sort order (0 = first)"),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_name(self):
        name = self.cleaned_data.get("name")
        if not self.user:
            raise ValidationError("User context required.")
        qs = AcademicYear.objects.filter(owner=self.user, name__iexact=name)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError("This academic year already exists.")
        return name


# ──────────────────────────────────────────────────────────────────────────────
# Semester form
# ──────────────────────────────────────────────────────────────────────────────

class SemesterForm(forms.ModelForm):
    class Meta:
        model = Semester
        fields = ["name", "order"]
        widgets = {
            "name":  _text('e.g. "Semester 1"'),
            "order": _number("Sort order (0 = first)"),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_name(self):
        name = self.cleaned_data.get("name")
        if not self.user:
            raise ValidationError("User context required.")
        qs = Semester.objects.filter(owner=self.user, name__iexact=name)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError("This semester already exists.")
        return name


# ══════════════════════════════════════════════════════════════════════════════
# Role-specific forms  (previously role_forms.py)
# ══════════════════════════════════════════════════════════════════════════════
#
#   ┌──────────────────────┬─────────────────────────────────────────────────┐
#   │ Form                 │ Use for                                         │
#   ├──────────────────────┼─────────────────────────────────────────────────┤
#   │ StudentMemberForm    │ Students (role = "student")                     │
#   │ TeacherMemberForm    │ Teachers / Faculty (role = "teacher")           │
#   │ GeneralMemberForm    │ General / Govt / Rural / Urban (role="general") │
#   └──────────────────────┴─────────────────────────────────────────────────┘
#
# Usage in views:
#   form = StudentMemberForm(request.POST, request.FILES, user=request.user)
#   if form.is_valid():
#       member = form.save_with_create()   # role is set automatically
# ──────────────────────────────────────────────────────────────────────────────


class _BaseMemberForm(_MemberStatusPolicyMixin, forms.ModelForm):
    """
    Common fields, validation, and save logic shared by all three role forms.

    Subclasses must:
    • Set MEMBER_ROLE to the appropriate role string.
    • Override Meta.fields to include only the fields relevant to that role.
    • Call super().__init__() and then apply any role-specific tweaks.
    """

    MEMBER_ROLE: str = ""  # overridden by each subclass

    # ── Select-or-create extras ───────────────────────────────────────────────
    new_department = forms.CharField(
        required=False,
        widget=_text("Type new department name…"),
        label="Or create a new department",
        help_text="Leave blank if you selected one above.",
    )
    new_course = forms.CharField(
        required=False,
        widget=_text("Type new course name…"),
        label="Or create a new course",
        help_text="Leave blank if you selected one above.",
    )
    new_year = forms.CharField(
        required=False,
        widget=_text("e.g. 3rd Year"),
        label="Or create a new academic year",
    )
    new_semester = forms.CharField(
        required=False,
        widget=_text("e.g. Semester 5"),
        label="Or create a new semester",
    )

    # ── Photo fields (blob-based) ─────────────────────────────────────────────
    photo_upload = forms.FileField(
        required=False,
        widget=_file(),
        label="Photo",
        help_text="Upload a JPG, PNG, GIF or WebP image (max 5 MB).",
    )
    clear_photo = forms.BooleanField(
        required=False,
        initial=False,
        label="Remove existing photo",
    )

    class Meta:
        model = Member
        # photo and photo_mime_type are handled via photo_upload / clear_photo.
        fields = [
            "first_name", "last_name", "email", "phone",
            "alternate_phone", "guardian_phone",
            "date_of_birth", "gender", "address",
            "department", "course", "year", "semester",
            "roll_number", "admission_year",
            "specialization", "academic_notes",
            "status",
        ]
        widgets = {
            "first_name":      _text("First name"),
            "last_name":       _text("Last name"),
            "email":           _email("email@example.com"),
            "phone":           _text("10-digit mobile number", maxlength="10"),
            "alternate_phone": _text("Alternate 10-digit number", maxlength="10"),
            "guardian_phone":  _text("Parent / guardian number", maxlength="10"),
            "date_of_birth":   _date(),
            "gender":          _select(),
            "address":         _textarea("Full postal address"),
            "department":      _select(),
            "course":          _select(),
            "year":            _select(),
            "semester":        _select(),
            "roll_number":     _text("e.g. CS2024001"),
            "admission_year":  _number("e.g. 2024", min="2000", max="2100"),
            "specialization":  _text("e.g. Machine Learning, Finance…"),
            "academic_notes":  _textarea("Additional remarks…", rows=2),
            "status":          _select(),
        }

    # ── Init ──────────────────────────────────────────────────────────────────

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

        # Restrict FK dropdowns to the current owner's data
        if user:
            self.fields["department"].queryset = (
                Department.objects.filter(owner=user).order_by("name")
            )
            if "course" in self.fields:
                self.fields["course"].queryset = (
                    Course.objects.filter(owner=user).order_by("name")
                )
            if "year" in self.fields:
                self.fields["year"].queryset = (
                    AcademicYear.objects.filter(owner=user).order_by("order", "name")
                )
            if "semester" in self.fields:
                self.fields["semester"].queryset = (
                    Semester.objects.filter(owner=user).order_by("order", "name")
                )
        else:
            for f in ("department", "course", "year", "semester"):
                if f in self.fields:
                    self.fields[f].queryset = self.fields[f].queryset.none()

        # All FK / optional fields are not required at the form level;
        # role-specific subclasses mark the ones they need as required.
        for f in ("department", "course", "year", "semester",
                  "alternate_phone", "guardian_phone",
                  "address",
                  "specialization", "academic_notes"):
            if f in self.fields:
                self.fields[f].required = False

        self._configure_status_policy()

    # ── Shared validation ─────────────────────────────────────────────────────

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if not self.user:
            raise ValidationError("User context is required for validation.")
        return _validate_library_member_email(self.user, email, instance=self.instance)

    def _validate_phone(self, field_name):
        phone = self.cleaned_data.get(field_name)
        if phone:
            if not phone.isdigit():
                raise ValidationError("Phone number must contain only digits.")
            if len(phone) != 10:
                raise ValidationError("Phone number must be exactly 10 digits.")
        return phone

    def clean_phone(self):
        return self._validate_phone("phone")

    def clean_alternate_phone(self):
        return self._validate_phone("alternate_phone")

    def clean_guardian_phone(self):
        return self._validate_phone("guardian_phone")

    def clean_photo_upload(self):
        """Validate uploaded photo size and MIME type."""
        photo = self.cleaned_data.get("photo_upload")
        if photo:
            if hasattr(photo, "size") and photo.size > 5 * 1024 * 1024:
                raise ValidationError("Photo must be less than 5 MB.")
            valid_types = ["image/jpeg", "image/png", "image/gif", "image/webp"]
            if hasattr(photo, "content_type") and photo.content_type not in valid_types:
                raise ValidationError("Only JPG, PNG, GIF or WebP images are allowed.")
            # Rewind so save_with_create / _compress_photo can read from the start
            try:
                photo.seek(0)
            except Exception:
                pass
        return photo

    def clean(self):
        cleaned = super().clean()
        # Verify FK objects belong to this owner
        for field, Model in (
            ("department", Department),
            ("course",     Course),
            ("year",       AcademicYear),
            ("semester",   Semester),
        ):
            if field not in self.fields:
                continue
            obj = cleaned.get(field)
            if obj and self.user and obj.owner != self.user:
                raise ValidationError(f"Invalid {field} selection.")
        return cleaned

    # ── Save helper ───────────────────────────────────────────────────────────

    def save_with_create(self, commit=True):
        """
        Extended save that:
        • Auto-sets member.role to MEMBER_ROLE.
        • Auto-sets member.owner to self.user.
        • Resolves Department / Course / AcademicYear / Semester via
          select-or-create using the new_* fields.
        • Handles photo blob: compresses + stores bytes, or clears on request.
        """
        if not self.user:
            raise ValueError("Cannot call save_with_create without a user.")
        if not self.MEMBER_ROLE:
            raise NotImplementedError("Subclass must set MEMBER_ROLE.")

        member = super().save(commit=False)
        member.owner = self.user
        member.role  = self.MEMBER_ROLE

        # ── Department ────────────────────────────────────────────────────────
        dept          = self.cleaned_data.get("department")
        new_dept_name = (self.cleaned_data.get("new_department") or "").strip()
        if not dept and new_dept_name:
            dept = Department.objects.filter(
                owner=self.user, name__iexact=new_dept_name
            ).first()
            if not dept:
                dept = Department.objects.create(
                    owner=self.user,
                    name=new_dept_name,
                    code=new_dept_name[:20].upper().replace(" ", "_"),
                )
        member.department = dept

        # ── Course (students only; skipped if not in form) ───────────────────
        if "course" in self.fields:
            course          = self.cleaned_data.get("course")
            new_course_name = (self.cleaned_data.get("new_course") or "").strip()
            if not course and new_course_name:
                course = Course.objects.filter(
                    owner=self.user, name__iexact=new_course_name
                ).first()
                if not course:
                    course = Course.objects.create(
                        owner=self.user,
                        name=new_course_name,
                        code=new_course_name[:20].upper().replace(" ", "_"),
                        duration=3,
                    )
            member.course = course
        else:
            member.course = None

        # ── Academic Year ─────────────────────────────────────────────────────
        if "year" in self.fields:
            year          = self.cleaned_data.get("year")
            new_year_name = (self.cleaned_data.get("new_year") or "").strip()
            if not year and new_year_name:
                year = AcademicYear.objects.filter(
                    owner=self.user, name__iexact=new_year_name
                ).first()
                if not year:
                    year = AcademicYear.objects.create(
                        owner=self.user, name=new_year_name
                    )
            member.year = year
        else:
            member.year = None

        # ── Semester ──────────────────────────────────────────────────────────
        if "semester" in self.fields:
            semester          = self.cleaned_data.get("semester")
            new_semester_name = (self.cleaned_data.get("new_semester") or "").strip()
            if not semester and new_semester_name:
                semester = Semester.objects.filter(
                    owner=self.user, name__iexact=new_semester_name
                ).first()
                if not semester:
                    semester = Semester.objects.create(
                        owner=self.user, name=new_semester_name
                    )
            member.semester = semester
        else:
            member.semester = None

        # ── Photo blob ────────────────────────────────────────────────────────
        photo_changed = False
        if self.cleaned_data.get("clear_photo"):
            # User ticked "Remove existing photo"
            member.photo = None
            member.photo_mime_type = ""
            photo_changed = True
        else:
            photo_file = self.cleaned_data.get("photo_upload")
            if photo_file:
                photo_bytes, mime = _compress_photo(photo_file)
                member.photo = photo_bytes
                member.photo_mime_type = mime
                photo_changed = True
            # If no new file uploaded, leave existing photo untouched

        if commit:
            member.save()
            # BinaryField has editable=False by default, so Django's UPDATE
            # query omits it.  Force-write photo columns whenever they changed.
            if photo_changed and member.pk:
                Member.objects.filter(pk=member.pk).update(
                    photo=member.photo,
                    photo_mime_type=member.photo_mime_type,
                )
        return member


# ══════════════════════════════════════════════════════════════════════════════
# 1. Student Member Form
# ══════════════════════════════════════════════════════════════════════════════

class StudentMemberForm(_BaseMemberForm):
    """
    Registration / edit form for student members (role = "student").

    Required (beyond the standard personal fields):
    • Department  (select or create)
    • Course      (select or create)
    • Academic Year
    • Roll Number
    • Admission Year

    Optional:
    • Semester, Specialization, Academic Notes
    • Alternate Phone, Guardian Phone
    • Address, Photo
    """

    MEMBER_ROLE = "student"

    class Meta(_BaseMemberForm.Meta):
        fields = [
            # Personal
            "first_name", "last_name", "email", "phone",
            "alternate_phone", "guardian_phone",
            "date_of_birth", "gender", "address",
            # Academic
            "department", "course",
            "year", "semester",
            "roll_number", "admission_year",
            "specialization", "academic_notes",
            # Library
            "status",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.is_school_library = bool(
            getattr(getattr(self.user, "library", None), "is_school_library", False)
        )

        # ── Required academic fields for a student ────────────────────────────
        self.fields["department"].required     = False   # required for college; hidden for school
        self.fields["course"].required         = False   # can use new_course
        self.fields["year"].required           = False   # can use new_year
        self.fields["roll_number"].required    = True
        self.fields["admission_year"].required = True

        # ── Helpful labels / help text ────────────────────────────────────────
        self.fields["guardian_phone"].label    = "Guardian / Parent Phone"
        self.fields["roll_number"].label       = "Roll Number"
        self.fields["admission_year"].label    = "Admission Year"
        if self.is_school_library:
            self.fields["course"].label            = "Class"
            self.fields["new_course"].label        = "Create new class"
            self.fields["specialization"].label    = "Section / Stream"
            self.fields["course"].help_text        = "Select an existing class or type a new one below."
            self.fields["year"].help_text          = "Select an existing session/year or type a new one below."
        else:
            self.fields["specialization"].label    = "Specialization / Elective"
            self.fields["department"].help_text    = "Select an existing department or type a new one below."
            self.fields["course"].help_text        = "Select an existing course or type a new one below."
            self.fields["year"].help_text          = "Select an existing year label or type a new one below."
        self.fields["academic_notes"].label    = "Academic Notes"

    def clean(self):
        cleaned = super().clean()

        if self.is_school_library:
            # School students do not require department or semester; they require Class (stored in course)
            cleaned["department"] = None
            cleaned["new_department"] = ""
            cleaned["semester"] = None
            cleaned["new_semester"] = ""
            if not cleaned.get("course") and not (cleaned.get("new_course") or "").strip():
                self.add_error("course", "Please select or enter a class.")
        else:
            # College / University students require Department and Course
            if not cleaned.get("department") and not (cleaned.get("new_department") or "").strip():
                self.add_error("department", "Please select or enter a department.")
            if not cleaned.get("course") and not (cleaned.get("new_course") or "").strip():
                self.add_error("course", "Please select or enter a course.")

        return cleaned


# ══════════════════════════════════════════════════════════════════════════════
# 2. Teacher / Faculty Member Form
# ══════════════════════════════════════════════════════════════════════════════

class TeacherMemberForm(_BaseMemberForm):
    """
    Registration / edit form for teaching / faculty members (role = "teacher").

    Teacher-specific extras:
    • designation  – free-text job title (e.g. "Assistant Professor").
      Stored in the `specialization` model field (no schema change needed).
    • employee_id  – optional staff ID.
      Stored in the `roll_number` model field (no schema change needed).

    Excluded compared to StudentMemberForm:
    • course, year, semester  – academic-year progression fields irrelevant
      for faculty.
    • guardian_phone          – not applicable.
    • admission_year          – not applicable.
    • roll_number             – repurposed as employee_id below.
    """

    MEMBER_ROLE = "teacher"

    # ── Teacher-specific (non-model) fields ───────────────────────────────────
    designation = forms.CharField(
        required=False,
        max_length=200,
        widget=_text("e.g. Assistant Professor, HOD, Librarian…"),
        label="Designation / Post",
        help_text="Stored in the Specialization field.",
    )
    employee_id = forms.CharField(
        required=False,
        max_length=50,
        widget=_text("Optional staff / employee ID"),
        label="Employee ID",
        help_text="Stored in the Roll Number field.",
    )
    additional_leave_days = forms.IntegerField(
        required=False,
        min_value=1,
        widget=_number("Add extra days…", min="1"),
        label="Add Extra Leave Days",
    )

    class Meta(_BaseMemberForm.Meta):
        fields = [
            # Personal
            "first_name", "last_name", "email", "phone",
            "alternate_phone",
            "date_of_birth", "gender", "address",
            # Professional
            "department",
            "academic_notes",
            # Library
            "status",
            "inactive_reason_type",
            "leave_days",
            "leave_start_date",
        ]
        widgets = {
            **_BaseMemberForm.Meta.widgets,
            "inactive_reason_type": _select(),
            "leave_days": _number("Number of leave days", min="1"),
            "leave_start_date": _date(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["department"].label     = "Department / Faculty"
        self.fields["academic_notes"].label = "Additional Notes"
        self.fields["department"].help_text = (
            "Select an existing department or type a new one below."
        )
        self.fields["inactive_reason_type"].required = False
        self.fields["inactive_reason_type"].choices = [
            ("", "— Select inactive reason —"),
            *Member.INACTIVE_REASON_CHOICES,
        ]
        self.fields["leave_days"].required = False
        self.fields["leave_start_date"].required = False

        # Populate designation / employee_id from instance on edit
        if self.instance and self.instance.pk:
            self.fields["designation"].initial = self.instance.specialization or ""
            self.fields["employee_id"].initial = self.instance.roll_number or ""

    def _validate_teacher_clearance(self, action_verb: str) -> None:
        """Ensure the teacher has no pending library obligations and is cleared."""
        if not (self.instance and self.instance.pk and self.user):
            return
        from .views import _build_blocking_reasons
        blocking = _build_blocking_reasons(self.instance, self.user)
        if blocking["has_blocking"]:
            details = []
            if blocking["active_loans"]:
                details.append(f"{blocking['active_loans']} unreturned book(s)")
            if blocking["lost_items"]:
                details.append(f"{blocking['lost_items']} unresolved lost item(s)")
            if blocking["unpaid_fine"] > 0:
                details.append(f"₹{blocking['unpaid_fine']:.2f} unpaid fine(s)")
            raise ValidationError(
                f"Library clearance is required before {action_verb} this teacher. "
                f"Pending obligations: {', '.join(details)}."
            )
        if self.instance.clearance_status != "cleared":
            raise ValidationError(
                f"Library clearance is required before {action_verb} this teacher. "
                "Please complete clearance in Clearance Check first."
            )

    def clean(self):
        cleaned = super().clean()
        target_status = cleaned.get("status") or self._original_status or "active"

        if target_status == "inactive":
            reason_type = (cleaned.get("inactive_reason_type") or "").strip()
            if reason_type not in (
                Member.INACTIVE_REASON_TRANSFERRED,
                Member.INACTIVE_REASON_ON_LEAVE,
            ):
                self.add_error(
                    "inactive_reason_type",
                    "Please select a reason for marking this teacher inactive (Transferred or On Leave).",
                )
            elif reason_type == Member.INACTIVE_REASON_ON_LEAVE:
                base_days = cleaned.get("leave_days")
                extra_days = cleaned.get("additional_leave_days") or 0
                if base_days is None and self.instance and self.instance.pk:
                    base_days = self.instance.leave_days
                total_days = (base_days or 0) + extra_days
                if total_days < 1:
                    self.add_error(
                        "leave_days",
                        "Please specify how many days of leave the teacher is taking (at least 1 day).",
                    )
                else:
                    cleaned["leave_days"] = total_days
            elif reason_type == Member.INACTIVE_REASON_TRANSFERRED:
                cleaned["leave_days"] = None
                cleaned["leave_start_date"] = None
                self._validate_teacher_clearance("transferring")
        else:
            cleaned["inactive_reason_type"] = ""
            cleaned["leave_days"] = None
            cleaned["leave_start_date"] = None
            if target_status == "retired" and self._original_status != "retired":
                self._validate_teacher_clearance("retiring")

        return cleaned

    def save_with_create(self, commit=True):
        # Map extra fields → model fields before the base save runs (accept template fallback names too)
        self.instance.specialization = (
            self.cleaned_data.get("designation")
            or self.data.get("specialization")
            or ""
        ).strip()
        self.instance.roll_number = (
            self.cleaned_data.get("employee_id")
            or self.data.get("roll_number")
            or ""
        ).strip() or None

        return super().save_with_create(commit=commit)


# ══════════════════════════════════════════════════════════════════════════════
# 3. General Member Form  (Government / Rural / Urban)
# ══════════════════════════════════════════════════════════════════════════════

class GeneralMemberForm(_BaseMemberForm):
    """
    Registration / edit form for general / community members (role = "general").

    Extra (non-model) fields:
    • occupation   – what the person does. Stored in `specialization`.
    • area_type    – Rural / Urban / Peri-urban.
      Prepended to `academic_notes` (e.g. "[Urban] Notes…").
    • govt_id      – optional government-issued ID number.
      Stored in `roll_number` (max 50 chars).
    • notes        – general notes. Combined with area_type in academic_notes.
    """

    MEMBER_ROLE = "general"

    AREA_CHOICES = [
        ("",           "– Select area type –"),
        ("urban",      "Urban"),
        ("rural",      "Rural"),
        ("peri_urban", "Peri-Urban"),
        ("other",      "Other"),
    ]

    # ── General-member-specific extra fields ──────────────────────────────────
    occupation = forms.CharField(
        required=False,
        max_length=200,
        widget=_text("e.g. Government Teacher, Farmer, Shopkeeper…"),
        label="Occupation",
        help_text="Stored in the Specialization field.",
    )
    area_type = forms.ChoiceField(
        required=False,
        choices=AREA_CHOICES,
        widget=_select(),
        label="Area Type",
        help_text="Rural / Urban classification.",
    )
    govt_id_type = forms.ChoiceField(
        required=True,
        choices=[("", "– Select ID card type –"), *Member.GOVT_ID_TYPE_CHOICES],
        widget=_select(),
        label="Government ID Type",
        error_messages={"required": "Please select a Government ID Type."},
    )
    govt_id = forms.CharField(
        required=False,
        max_length=50,
        widget=_text("Aadhaar / Voter ID / PAN / Other govt. ID"),
        label="Government ID Number",
        help_text="Stored in the Roll Number field.",
    )
    govt_id_upload = forms.FileField(
        required=False,
        widget=_file(accept="image/jpeg,image/png,image/webp,application/pdf"),
        label="Government ID Card Photo / PDF",
        help_text="Upload JPG, PNG, WebP, or PDF (max 5 MB). Stored encrypted.",
    )
    clear_govt_id = forms.BooleanField(
        required=False,
        initial=False,
        label="Remove existing Government ID document",
    )
    notes = forms.CharField(
        required=False,
        widget=_textarea("Any other relevant information…", rows=3),
        label="Notes",
        help_text="General notes about this member.",
    )

    class Meta(_BaseMemberForm.Meta):
        fields = [
            # Personal
            "first_name", "last_name", "email", "phone",
            "alternate_phone",
            "date_of_birth", "gender", "address",
            # Affiliation (optional)
            "department",
            # Library
            "status",
        ]
        widgets = {
            **_BaseMemberForm.Meta.widgets,
            "address": _textarea("House No., Village/Town, District, State, PIN", rows=3),
        }

    def __init__(self, *args, **kwargs):
        if args and args[0] is not None and "govt_id" not in args[0] and args[0].get("roll_number"):
            mutable_data = args[0].copy()
            mutable_data["govt_id"] = mutable_data.get("roll_number", "")
            args = (mutable_data, *args[1:])
        super().__init__(*args, **kwargs)

        self.fields["department"].label     = "Organisation / Institution (optional)"
        self.fields["department"].help_text = (
            "Leave blank for community / general members with no institution, "
            "or select / create one if applicable."
        )
        self.fields["alternate_phone"].label = "Alternate Contact Number"

        # Populate extra fields from instance on edit
        if self.instance and self.instance.pk:
            app_record = getattr(self.instance, "application_record", None)
            self.fields["occupation"].initial = self.instance.specialization or ""
            self.fields["govt_id"].initial    = self.instance.roll_number or ""
            self.fields["govt_id_type"].initial = (
                self.instance.govt_id_type
                or (app_record.id_type if app_record else "")
            )

            # Parse area_type out of academic_notes if stored as "[area_type] …"
            import re
            notes_raw = self.instance.academic_notes or ""
            m = re.match(r"^\[([^\]]+)\]\s*", notes_raw)
            if m:
                stored_area = m.group(1).lower().replace("-", "_").replace(" ", "_")
                self.fields["area_type"].initial = stored_area
                self.fields["notes"].initial     = notes_raw[m.end():]
            else:
                self.fields["notes"].initial = notes_raw

    def clean(self):
        cleaned = super().clean()
        govt_id_num = (
            cleaned.get("govt_id")
            or self.data.get("roll_number")
            or ""
        ).strip()
        if not govt_id_num:
            self.add_error("govt_id", "Please enter the Government ID Number.")

        has_new_upload = bool(cleaned.get("govt_id_upload"))
        has_existing_doc = False
        if self.instance and self.instance.pk and not cleaned.get("clear_govt_id"):
            app_record = getattr(self.instance, "application_record", None)
            has_existing_doc = bool(
                self.instance.govt_id_document
                or (app_record and getattr(app_record, "identity_document", None))
            )
        if not has_new_upload and not has_existing_doc:
            self.add_error(
                "govt_id_upload",
                "Please upload a Government ID Card Photo or PDF.",
            )
        return cleaned

    def clean_govt_id_upload(self):
        upload = self.cleaned_data.get("govt_id_upload")
        if not upload:
            return None
        from core.security import validate_uploaded_image, validate_uploaded_pdf
        ext = (getattr(upload, "name", "") or "").rsplit(".", 1)[-1].lower()
        is_pdf = ext == "pdf" or getattr(upload, "content_type", "") == "application/pdf"
        try:
            if is_pdf:
                raw, mime = validate_uploaded_pdf(upload, max_bytes=5 * 1024 * 1024)
            else:
                raw, mime = validate_uploaded_image(
                    upload,
                    max_bytes=5 * 1024 * 1024,
                    allowed_mimes=("image/jpeg", "image/png", "image/webp"),
                )
        except ValueError as exc:
            raise ValidationError(str(exc))
        from .models import encrypt_application_identity_document
        import re as _re
        safe_name = (
            _re.sub(
                r"[^A-Za-z0-9._-]",
                "_",
                (getattr(upload, "name", "") or "govt-id").split("/")[-1].split("\\")[-1],
            )
            or "govt-id"
        )[:180]
        return {
            "data": encrypt_application_identity_document(raw),
            "mime": mime,
            "name": safe_name,
        }

    def save_with_create(self, commit=True):
        import re

        # ── Map extra fields → model fields (accept template fallback names too)
        self.instance.specialization = (
            self.cleaned_data.get("occupation")
            or self.data.get("specialization")
            or ""
        ).strip() or None

        self.instance.roll_number = (
            self.cleaned_data.get("govt_id")
            or self.data.get("roll_number")
            or ""
        ).strip() or None

        govt_id_type_val = (self.cleaned_data.get("govt_id_type") or "").strip()
        if govt_id_type_val or "govt_id_type" in self.data:
            self.instance.govt_id_type = govt_id_type_val

        govt_id_doc = self.cleaned_data.get("govt_id_upload")
        if govt_id_doc:
            self.instance.govt_id_document = govt_id_doc["data"]
            self.instance.govt_id_document_mime = govt_id_doc["mime"]
            self.instance.govt_id_document_name = govt_id_doc["name"]
        elif self.cleaned_data.get("clear_govt_id"):
            self.instance.govt_id_document = None
            self.instance.govt_id_document_mime = ""
            self.instance.govt_id_document_name = ""

        # Pack area_type + notes → academic_notes
        area  = self.cleaned_data.get("area_type", "").strip()
        notes = (
            self.cleaned_data.get("notes")
            or self.data.get("academic_notes")
            or ""
        ).strip()
        if area:
            label = dict(self.AREA_CHOICES).get(area, area).capitalize()
            self.instance.academic_notes = f"[{label}] {notes}".strip()
        else:
            self.instance.academic_notes = notes or None

        return super().save_with_create(commit=commit)


# ══════════════════════════════════════════════════════════════════════════════
# 4. Bulk Member Import (Excel / CSV)
# ══════════════════════════════════════════════════════════════════════════════

class MemberImportForm(forms.Form):
    """Upload form for bulk importing members from .xlsx or .csv."""

    import_file = forms.FileField(
        label="Excel or CSV File (.xlsx / .csv)",
        help_text="Upload a .xlsx or .csv file matching the Member Import Template.",
    )

    def clean_import_file(self):
        upload = self.cleaned_data["import_file"]
        name = (upload.name or "").lower()
        if not (name.endswith(".xlsx") or name.endswith(".csv")):
            raise ValidationError("Only .xlsx or .csv files are supported.")
        if upload.size > 5 * 1024 * 1024:
            raise ValidationError("File size must be under 5 MB.")
        upload.seek(0)
        return upload


def parse_member_import_rows(
    file_obj,
    user,
    *,
    default_role: str = "student",
    allowed_roles: tuple[str, ...] | None = None,
):
    """
    Parse an uploaded .xlsx or .csv file into preview row dicts:
        {
          "row": int,
          "data": dict,
          "status": "new" | "duplicate" | "error",
          "errors": [str, ...],
        }
    """
    import csv
    import io
    import re
    from datetime import datetime as _dt

    _COL_MAP = {
        "first name": "first_name",
        "first_name": "first_name",
        "last name": "last_name",
        "last_name": "last_name",
        "email": "email",
        "phone": "phone",
        "mobile": "phone",
        "date of birth": "date_of_birth",
        "dob": "date_of_birth",
        "date_of_birth": "date_of_birth",
        "gender": "gender",
        "role": "role",
        "department": "department",
        "course": "course",
        "academic year": "year",
        "year": "year",
        "semester": "semester",
        "roll number": "roll_number",
        "roll / employee id": "roll_number",
        "roll_number": "roll_number",
        "admission year": "admission_year",
        "admission_year": "admission_year",
        "address": "address",
    }

    raw = file_obj.read()
    fname = (getattr(file_obj, "name", "") or "").lower()
    all_rows = []

    if fname.endswith(".csv"):
        text = raw.decode("utf-8-sig", errors="replace")
        all_rows = list(csv.reader(io.StringIO(text)))
    else:
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        ws = wb["Members"] if "Members" in wb.sheetnames else wb.active
        all_rows = list(ws.iter_rows(values_only=True))
        wb.close()

    if not all_rows:
        return []

    header_idx = None
    for i, row in enumerate(all_rows):
        norm = [str(c).strip().lower() if c is not None else "" for c in row]
        if "email" in norm or "first name" in norm or "first_name" in norm:
            header_idx = i
            break
    if header_idx is None:
        return []

    col_map = {}
    for ci, h in enumerate(all_rows[header_idx]):
        key = _COL_MAP.get(str(h).strip().lower() if h is not None else "")
        if key:
            col_map[ci] = key

    existing_emails = {
        e.strip().lower()
        for e in Member.objects.filter(owner=user).values_list("email", flat=True)
        if e
    }
    existing_emails.update(
        e.strip().lower()
        for e in Member.objects.filter(owner=user, user__isnull=False).values_list("user__email", flat=True)
        if e
    )
    if getattr(user, "email", None):
        existing_emails.add(user.email.strip().lower())
    try:
        lib_email = getattr(user.library, "institute_email", "")
        if lib_email:
            existing_emails.add(lib_email.strip().lower())
    except Exception:
        pass
    seen_emails = set()
    results = []

    for row_num, raw_row in enumerate(all_rows[header_idx + 1: header_idx + 2001], start=header_idx + 2):
        if all(v is None or str(v).strip() == "" for v in raw_row):
            continue

        row_dict = {k: (raw_row[ci] if ci < len(raw_row) else None) for ci, k in col_map.items()}
        fn_check = str(row_dict.get("first_name") or "").strip().lower()
        if fn_check.startswith("required"):
            continue

        errors = []
        first_name = str(row_dict.get("first_name") or "").strip()
        last_name = str(row_dict.get("last_name") or "").strip()
        email = str(row_dict.get("email") or "").strip().lower()

        raw_phone = row_dict.get("phone")
        if isinstance(raw_phone, float) and raw_phone.is_integer():
            phone = str(int(raw_phone))
        else:
            phone = re.sub(r"\D", "", str(raw_phone or ""))

        if not first_name:
            errors.append("First Name is required.")
        if not last_name:
            errors.append("Last Name is required.")
        if not email or "@" not in email:
            errors.append("Valid Email is required.")
        if not re.match(r"^[6-9]\d{9}$", phone):
            errors.append("Phone must be a valid 10-digit Indian mobile number.")

        raw_dob = row_dict.get("date_of_birth")
        dob_str = ""
        if hasattr(raw_dob, "strftime"):
            dob_str = raw_dob.strftime("%Y-%m-%d")
        else:
            dob_raw_s = str(raw_dob or "").strip()
            for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
                try:
                    dob_str = _dt.strptime(dob_raw_s, fmt).strftime("%Y-%m-%d")
                    break
                except ValueError:
                    continue
        if not dob_str:
            errors.append("Date of Birth is required (YYYY-MM-DD).")
        else:
            try:
                if _dt.strptime(dob_str, "%Y-%m-%d").date() > _dt.today().date():
                    errors.append("Date of Birth cannot be in the future.")
            except ValueError:
                errors.append("Invalid Date of Birth.")

        g_raw = str(row_dict.get("gender") or "M").strip().upper()
        gender = "M" if g_raw in ("M", "MALE") else ("F" if g_raw in ("F", "FEMALE") else ("O" if g_raw in ("O", "OTHER") else ""))
        if not gender:
            errors.append("Gender must be M, F, or O.")

        if allowed_roles is None:
            lib = getattr(user, "library", None)
            effective_allowed = (
                lib.allowed_role_codes
                if lib is not None and hasattr(lib, "allowed_role_codes")
                else ("student", "teacher", "general")
            )
        else:
            effective_allowed = tuple(allowed_roles)
        fallback_role = default_role if default_role in effective_allowed else effective_allowed[0]
        r_raw = str(row_dict.get("role") or fallback_role).strip().lower()
        role = r_raw if r_raw in effective_allowed else fallback_role

        adm_raw = row_dict.get("admission_year")
        adm_year = None
        if adm_raw not in (None, ""):
            try:
                adm_year = int(float(adm_raw))
            except (TypeError, ValueError):
                errors.append("Admission Year must be numeric.")

        is_dup = False
        if email:
            if email in existing_emails:
                is_dup = True
            elif email in seen_emails:
                errors.append("Duplicate email inside uploaded file.")
            else:
                seen_emails.add(email)

        status = "error" if errors else ("duplicate" if is_dup else "new")
        results.append({
            "row": row_num,
            "status": status,
            "errors": errors,
            "data": {
                "first_name": first_name,
                "last_name": last_name,
                "email": email,
                "phone": phone,
                "date_of_birth": dob_str,
                "gender": gender,
                "role": role,
                "department": str(row_dict.get("department") or "").strip(),
                "course": str(row_dict.get("course") or "").strip(),
                "year": str(row_dict.get("year") or "").strip(),
                "semester": str(row_dict.get("semester") or "").strip(),
                "roll_number": str(row_dict.get("roll_number") or "").strip(),
                "admission_year": adm_year,
                "address": str(row_dict.get("address") or "").strip(),
            },
        })

    return results
