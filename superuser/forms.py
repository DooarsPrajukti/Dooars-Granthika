"""
superuser/forms.py
==================
Forms for the Dooars Granthika SaaS Superuser Dashboard.
All forms align with the REAL accounts.Library / accounts.Subscription models.
"""

from django import forms
from django.utils.text import slugify
from .models import Invoice, BillingTransaction
from subscriptions.models import Plan

# ─────────────────────────────────────────────
#  Plan Forms
# ─────────────────────────────────────────────

PLAN_SLUG_CHOICES = [
    ('free',       'Free'),
    ('basic',      'Basic'),
    ('silver',     'Silver'),
    ('gold',       'Gold'),
    ('pro',        'Pro'),
    ('enterprise', 'Enterprise'),
]
# → [('free','free'), ('basic','basic'), ('silver','silver'),
#    ('gold','gold'), ('pro','pro'), ('enterprise','enterprise')]


class PlanForm(forms.ModelForm):
    """Create or edit a Plan definition, including Superuser-controlled portal flags."""

    class Meta:
        model  = Plan
        fields = [
            'name', 'slug', 'description', 'price', 'billing_cycle',
            'duration_days', 'max_books', 'max_book_copies',
            'max_members', 'max_staff',
            'allow_student_portal', 'allow_teacher_portal',
            'allow_member_portal', 'allow_advance_booking',
            'allow_reports', 'allow_export', 'allow_sms',
            'allow_email_reminders', 'allow_api_access',
            'allow_custom_branding', 'priority_support',
            'is_popular', 'is_active',
        ]
        widgets = {
            'name': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'e.g. Pro, Enterprise…',
            }),
            'slug': forms.Select(
                choices=PLAN_SLUG_CHOICES,
                attrs={'class': 'form-control'},
            ),
            'description': forms.Textarea(attrs={
                'class': 'form-control', 'rows': 3,
                'placeholder': 'Describe what this plan offers…',
            }),
            'price': forms.NumberInput(attrs={
                'class': 'form-control', 'placeholder': '0.00',
                'step': '0.01', 'min': '0',
            }),
            'billing_cycle': forms.Select(
                choices=Plan.BILLING_CHOICES,
                attrs={'class': 'form-control'},
            ),
            'duration_days': forms.NumberInput(attrs={
                'class': 'form-control', 'min': '1',
            }),
            'max_books': forms.NumberInput(attrs={
                'class': 'form-control',
                'placeholder': 'Leave blank for unlimited',
            }),
            'max_book_copies': forms.NumberInput(attrs={
                'class': 'form-control',
                'placeholder': 'Leave blank for unlimited',
            }),
            'max_members': forms.NumberInput(attrs={
                'class': 'form-control',
                'placeholder': 'Leave blank for unlimited',
            }),
            'max_staff': forms.NumberInput(attrs={
                'class': 'form-control',
                'placeholder': 'Leave blank for unlimited',
            }),
            'allow_student_portal':  forms.CheckboxInput(attrs={'id': 'allow_student_portal'}),
            'allow_teacher_portal':  forms.CheckboxInput(attrs={'id': 'allow_teacher_portal'}),
            'allow_member_portal':   forms.CheckboxInput(attrs={'id': 'allow_member_portal'}),
            'allow_advance_booking': forms.CheckboxInput(attrs={'id': 'allow_advance_booking'}),
            'allow_reports':         forms.CheckboxInput(attrs={'id': 'allow_reports'}),
            'allow_export':          forms.CheckboxInput(attrs={'id': 'allow_export'}),
            'allow_sms':             forms.CheckboxInput(attrs={'id': 'allow_sms'}),
            'allow_email_reminders': forms.CheckboxInput(attrs={'id': 'allow_email_reminders'}),
            'allow_api_access':      forms.CheckboxInput(attrs={'id': 'allow_api_access'}),
            'allow_custom_branding': forms.CheckboxInput(attrs={'id': 'allow_custom_branding'}),
            'priority_support':      forms.CheckboxInput(attrs={'id': 'priority_support'}),
            'is_popular':            forms.CheckboxInput(attrs={'id': 'is_popular'}),
            'is_active':             forms.CheckboxInput(attrs={'id': 'is_active'}),
        }

    def clean_price(self):
        price = self.cleaned_data.get('price')
        if price is not None and price < 0:
            raise forms.ValidationError('Price cannot be negative.')
        return price

    def save(self, commit=True):
        plan = super().save(commit=False)
        if plan.slug in Plan.TIER_RANK:
            plan.tier = plan.slug
        plan.is_free = (plan.slug == Plan.TIER_FREE or plan.price == 0)
        if commit:
            plan.save()
        return plan


class PlanDeleteForm(forms.Form):
    confirm = forms.BooleanField(
        required=True,
        label='I understand this action cannot be undone.',
        error_messages={'required': 'You must confirm the deletion.'},
    )


# ─────────────────────────────────────────────
#  Library Filter
# ─────────────────────────────────────────────

class LibraryFilterForm(forms.Form):
    PLAN_CHOICES = [('', 'All Plans')] + PLAN_SLUG_CHOICES

    STATUS_CHOICES = [
        ('',        'All'),
        ('active',  'Active'),
        ('expired', 'Expired'),
    ]

    plan   = forms.ChoiceField(
                choices=PLAN_CHOICES, required=False,
                widget=forms.Select(attrs={'class': 'filter-select'}))
    status = forms.ChoiceField(
                choices=STATUS_CHOICES, required=False,
                widget=forms.Select(attrs={'class': 'filter-select'}))
    q      = forms.CharField(
                required=False,
                widget=forms.TextInput(attrs={
                    'class': 'filter-search-input',
                    'placeholder': 'Search name, code or email…',
                }))


class LibrarySuspendForm(forms.Form):
    """Reason when suspending a library or subscription."""
    reason = forms.CharField(
        required=False,
        label='Reason (optional)',
        widget=forms.Textarea(attrs={
            'class': 'form-control', 'rows': 3,
            'placeholder': 'e.g. Outstanding payment, policy violation…',
        }),
    )


# ─────────────────────────────────────────────
#  Subscription Filter / Actions
# ─────────────────────────────────────────────

class SubscriptionFilterForm(forms.Form):
    PLAN_CHOICES = [('', 'All Plans')] + PLAN_SLUG_CHOICES
    STATUS_CHOICES = [
        ('',        'All'),
        ('active',  'Active'),
        ('expired', 'Expired'),
    ]

    plan   = forms.ChoiceField(
                choices=PLAN_CHOICES, required=False,
                widget=forms.Select(attrs={'class': 'filter-select'}))
    status = forms.ChoiceField(
                choices=STATUS_CHOICES, required=False,
                widget=forms.Select(attrs={'class': 'filter-select'}))
    q      = forms.CharField(
                required=False,
                widget=forms.TextInput(attrs={
                    'class': 'filter-search-input',
                    'placeholder': 'Search library name or code…',
                }))


class SubscriptionActivateForm(forms.Form):
    """No extra fields needed — POST is enough for activate."""
    pass


class CancelSubscriptionForm(forms.Form):
    REASON_CHOICES = [
        ('',                '— Select reason —'),
        ('non_payment',     'Non-payment'),
        ('library_request', 'Library request'),
        ('policy_violation','Policy violation'),
        ('plan_downgrade',  'Plan downgrade'),
        ('other',           'Other'),
    ]
    reason = forms.ChoiceField(
        choices=REASON_CHOICES, required=True,
        widget=forms.Select(attrs={'class': 'form-control'}),
    )
    notes  = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={
            'class': 'form-control', 'rows': 2,
            'placeholder': 'Additional notes…',
        }),
    )


# ─────────────────────────────────────────────
#  Billing Transaction Filter
# ─────────────────────────────────────────────

class BillingTransactionFilterForm(forms.Form):
    STATUS_CHOICES = [('', 'All')] + list(BillingTransaction.STATUS_CHOICES)
    TYPE_CHOICES   = [('', 'All Types')] + list(BillingTransaction.TYPE_CHOICES)

    status = forms.ChoiceField(
                choices=STATUS_CHOICES, required=False,
                widget=forms.Select(attrs={'class': 'filter-select'}))
    type   = forms.ChoiceField(
                choices=TYPE_CHOICES, required=False,
                widget=forms.Select(attrs={'class': 'filter-select'}))
    q      = forms.CharField(
                required=False,
                widget=forms.TextInput(attrs={
                    'class': 'filter-search-input',
                    'placeholder': 'Search ref or library…',
                }))


# ─────────────────────────────────────────────
#  Invoice Filter
# ─────────────────────────────────────────────

class InvoiceFilterForm(forms.Form):
    STATUS_CHOICES = [('', 'All')] + list(Invoice.STATUS_CHOICES)

    status = forms.ChoiceField(
                choices=STATUS_CHOICES, required=False,
                widget=forms.Select(attrs={'class': 'filter-select'}))
    q      = forms.CharField(
                required=False,
                widget=forms.TextInput(attrs={
                    'class': 'filter-search-input',
                    'placeholder': 'Invoice # or library…',
                }))