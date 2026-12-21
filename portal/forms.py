"""
portal/forms.py
===============
Forms for Teacher Classrooms, Study Material uploads, Book Pre-Booking,
and Portal password change.
"""

import os
from urllib.parse import urlparse

from django import forms
from core.security import ALLOWED_STUDY_MATERIAL_EXTENSIONS, BLOCKED_STUDY_MATERIAL_EXTENSIONS
from .models import Classroom, StudyMaterial


MAX_MATERIAL_BYTES = 15 * 1024 * 1024  # 15 MB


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
