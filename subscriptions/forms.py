"""subscriptions/forms.py"""

from django import forms
from .models import Plan


class PlanForm(forms.ModelForm):
    max_members = forms.IntegerField(required=False, min_value=0, widget=forms.NumberInput(attrs={"placeholder": "Leave blank for unlimited"}))
    max_books = forms.IntegerField(required=False, min_value=0, widget=forms.NumberInput(attrs={"placeholder": "Leave blank for unlimited"}))
    max_book_copies = forms.IntegerField(required=False, min_value=0, widget=forms.NumberInput(attrs={"placeholder": "Leave blank for unlimited"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and (
            self.instance.is_free or self.instance.tier == Plan.TIER_FREE
        ):
            # Free plans never expire; keep the ignored form value readable
            # instead of exposing the legacy 100-year sentinel as plan length.
            self.initial["duration_days"] = 365

    class Meta:
        model  = Plan
        fields = [
            "name", "slug", "tier", "tagline", "description",
            "price", "billing_cycle", "duration_days", "is_free",
            "max_members", "max_books", "max_book_copies",
            "allow_reports", "allow_export", "allow_sms",
            "allow_email_reminders", "allow_api_access",
            "allow_custom_branding", "allow_advance_booking",
            "allow_student_portal", "allow_teacher_portal", "allow_member_portal",
            "priority_support",
            "is_popular", "is_active", "display_order",
        ]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "tagline":     forms.TextInput(attrs={"placeholder": "One-line pitch for this plan"}),
        }

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("is_free") and cleaned.get("price", 0) > 0:
            raise forms.ValidationError("A free plan must have a price of ₹0.")
        return cleaned
