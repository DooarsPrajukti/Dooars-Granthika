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
from core.security import ALLOWED_STUDY_MATERIAL_EXTENSIONS, BLOCKED_STUDY_MATERIAL_EXTENSIONS
from .models import BookAcquisitionRequest, ClearanceRequest, Classroom, StudyMaterial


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
        fields = ["name", "subject", "section", "description"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. B.Sc. Computer Science — Sem 3"}),
            "subject": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Data Structures"}),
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
        fields = ["title", "material_type", "description", "external_url"]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Unit 2 Lecture Notes — Binary Trees"}),
            "material_type": forms.Select(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3, "placeholder": "Summary or instructions for students…"}),
            "external_url": forms.URLInput(attrs={"class": "form-control", "placeholder": "https://... (optional video or resource link)"}),
        }

    def clean_upload_file(self):
        f = self.cleaned_data.get("upload_file")
        if f is None:
            return None
        if f.size > MAX_MATERIAL_BYTES:
            raise forms.ValidationError("Uploaded file must be 15 MB or smaller.")
        ext = os.path.splitext(f.name or "")[1].lower()
        if ext in BLOCKED_STUDY_MATERIAL_EXTENSIONS or (ext and ext not in ALLOWED_STUDY_MATERIAL_EXTENSIONS):
            raise forms.ValidationError(
                "Unsupported file type. Allowed formats: PDF, DOC/DOCX, PPT/PPTX, XLS/XLSX, TXT, CSV, images, ZIP."
            )
        return f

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
        if not upload_file and not external_url:
            raise forms.ValidationError("Please upload a study material file or provide an external resource URL.")
        return cleaned
