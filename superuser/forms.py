"""
superuser/forms.py
==================
Forms for the Dooars Granthika SaaS Superuser Dashboard.
All forms align with the REAL accounts.Library / accounts.Subscription models.
"""

from django import forms
from django.db import transaction
from django.utils.text import slugify
from .models import Invoice, BillingTransaction
from subscriptions.models import CommonFeature, Feature, FeatureAccessAuditLog, Plan, PlanEntitlement

# ─────────────────────────────────────────────
#  Plan Forms
# ─────────────────────────────────────────────

PLAN_SLUG_CHOICES = [
    ('free',       'Free'),
    ('basic',      'Basic'),
    ('e',          'E'),
    ('silver',     'Silver'),
    ('gold',       'Gold'),
    ('pro',        'Pro'),
    ('plus',       'Plus'),
    ('proplus',    'ProPlus'),
    ('max',        'Max'),
    ('enterprise', 'Enterprise'),
]
# → [('free','free'), ('basic','basic'), ('silver','silver'),
#    ('gold','gold'), ('pro','pro'), ('enterprise','enterprise')]


class PlanForm(forms.ModelForm):
    """Edit plan details and its independently selected feature entitlements."""

    max_books = forms.IntegerField(required=False, min_value=0, widget=forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'Leave blank for unlimited'}))
    max_book_copies = forms.IntegerField(required=False, min_value=0, widget=forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'Leave blank for unlimited'}))
    max_members = forms.IntegerField(required=False, min_value=0, widget=forms.NumberInput(attrs={'class': 'form-control', 'placeholder': 'Leave blank for unlimited'}))
    selected_features = forms.ModelMultipleChoiceField(
        queryset=Feature.objects.none(), required=False,
        widget=forms.CheckboxSelectMultiple,
        label='Feature access',
    )
    confirm_entitlement_change = forms.BooleanField(
        required=False,
        label='I reviewed these entitlements and understand they apply to this plan’s active subscriptions.',
    )
    confirm_publish = forms.BooleanField(required=False, label='I reviewed this plan and confirm it can be published.')
    confirm_zero_price = forms.BooleanField(required=False, label='I explicitly confirm this is a zero-price plan.')

    class Meta:
        model  = Plan
        fields = [
            'name', 'slug', 'description', 'price', 'billing_cycle',
            'duration_days', 'max_books', 'max_book_copies',
            'max_members',
            'is_popular',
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
            'is_popular':            forms.CheckboxInput(attrs={'id': 'is_popular'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        action = (self.data.get('plan_action') or ('save' if self.instance and self.instance.pk else 'draft')) if self.is_bound else ('save' if self.instance and self.instance.pk else 'draft')
        self.plan_action = action if action in {'draft', 'save', 'publish'} else ('save' if self.instance and self.instance.pk else 'draft')
        if not (self.instance and self.instance.pk):
            self.initial.update({
                'name': '', 'slug': '', 'description': '', 'price': None,
                'billing_cycle': '', 'duration_days': None,
                'max_members': None, 'max_books': None, 'max_book_copies': None,
            })
        # Browser-level required attributes would block the Save as Draft button
        # on an incomplete draft. Enforce these requirements per action below.
        for field_name in ('name', 'slug', 'price', 'billing_cycle', 'duration_days'):
            self.fields[field_name].required = False
        self.fields['slug'].widget = forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'custom-plan-name', 'autocomplete': 'off'})
        selectable = Feature.objects.filter(
            is_active=True,
            implementation_status__in=(Feature.STATUS_IMPLEMENTED, Feature.STATUS_PARTIAL),
        ).exclude(key='staff_limit').exclude(feature_type=Feature.TYPE_LIMIT).exclude(common_configuration__is_enabled=True)
        if self.instance and self.instance.pk:
            selectable = selectable | Feature.objects.filter(
                plan_entitlements__plan=self.instance,
                plan_entitlements__is_enabled=True,
            ).exclude(feature_type=Feature.TYPE_LIMIT).exclude(key='staff_limit').exclude(common_configuration__is_enabled=True)
            self.fields['selected_features'].initial = self.instance.feature_entitlements.filter(
                is_enabled=True
            ).exclude(feature__feature_type=Feature.TYPE_LIMIT).exclude(feature__key='staff_limit').exclude(feature__common_configuration__is_enabled=True).values_list('feature_id', flat=True)
        self.fields['selected_features'].queryset = selectable.distinct().order_by(
            'group__sort_order', 'sort_order', 'name'
        )

    def clean_price(self):
        price = self.cleaned_data.get('price')
        if price is not None and price < 0:
            raise forms.ValidationError('Price cannot be negative.')
        return price

    def clean(self):
        cleaned = super().clean()
        price = cleaned.get('price')
        if price is not None and price == 0 and not cleaned.get('confirm_zero_price'):
            self.add_error('confirm_zero_price', 'Confirm the zero-price plan explicitly.')
        if self.plan_action == 'draft':
            return cleaned
        if not cleaned.get('name', '').strip():
            self.add_error('name', 'Enter a plan name before saving changes or publishing.')
        if not cleaned.get('slug', '').strip():
            self.add_error('slug', 'Enter a unique URL-safe slug before saving changes or publishing.')
        if cleaned.get('price') is None:
            self.add_error('price', 'Enter a price before saving changes or publishing.')
        if not cleaned.get('billing_cycle'):
            if price is not None and price == 0:
                cleaned['billing_cycle'] = Plan.BILLING_MONTHLY
            else:
                self.add_error('billing_cycle', 'Select a billing cycle before saving changes or publishing.')
        if cleaned.get('duration_days') is None:
            self.add_error('duration_days', 'Enter a duration before saving changes or publishing.')
        elif cleaned.get('duration_days') <= 0:
            self.add_error('duration_days', 'Duration must be a positive number of days.')
        if self.plan_action == 'publish':
            if not cleaned.get('confirm_publish'):
                self.add_error('confirm_publish', 'Confirm the plan configuration before publishing.')
            if cleaned.get('max_members') is None or cleaned.get('max_books') is None or cleaned.get('max_book_copies') is None:
                if not cleaned.get('confirm_entitlement_change'):
                    self.add_error('confirm_entitlement_change', 'Review blank usage limits as Unlimited and confirm before publishing.')
        selected = cleaned.get('selected_features')
        if selected is None:
            return cleaned
        selected_ids = {feature.pk for feature in selected}
        common_ids = set(CommonFeature.objects.filter(
            is_enabled=True,
            feature__is_active=True,
            feature__implementation_status__in=(Feature.STATUS_IMPLEMENTED, Feature.STATUS_PARTIAL),
        ).values_list('feature_id', flat=True))
        provided_ids = selected_ids | common_ids
        for feature in selected:
            missing = feature.dependencies.exclude(pk__in=provided_ids)
            if missing.exists():
                names = ', '.join(missing.values_list('name', flat=True))
                self.add_error('selected_features', f'{feature.name} requires: {names}. Select those features manually.')
        graph = {feature.pk: set(feature.dependencies.values_list('pk', flat=True)) for feature in Feature.objects.filter(is_active=True)}
        visiting, visited = set(), set()
        def has_cycle(node):
            if node in visiting:
                return True
            if node in visited:
                return False
            visiting.add(node)
            if any(has_cycle(child) for child in graph.get(node, set())):
                return True
            visiting.remove(node)
            visited.add(node)
            return False
        if any(has_cycle(node) for node in selected_ids if node not in visited):
            self.add_error('selected_features', 'The selected feature dependencies contain a circular requirement. Correct the catalog before publishing.')
        if self.instance and self.instance.pk and self.plan_action != 'draft':
            current_ids = set(self.instance.feature_entitlements.filter(is_enabled=True).exclude(feature__feature_type=Feature.TYPE_LIMIT).exclude(feature__key='staff_limit').exclude(feature__common_configuration__is_enabled=True).values_list('feature_id', flat=True))
            limit_fields = ('max_members', 'max_books', 'max_book_copies')
            limits_changed = any(
                cleaned.get(field_name) != getattr(self.instance, field_name)
                for field_name in limit_fields
            )
            changed = selected_ids != current_ids or limits_changed
            if (not self.instance.feature_catalog_managed or changed) and not cleaned.get('confirm_entitlement_change'):
                self.add_error('confirm_entitlement_change', 'Review and confirm the feature access change before saving this plan.')
        return cleaned

    @transaction.atomic
    def save(self, commit=True):
        plan = super().save(commit=False)
        if not (plan.slug or '').strip():
            plan.slug = None
        else:
            plan.slug = plan.slug.strip().lower()
        plan.name = (plan.name or '').strip()
        if plan.slug in Plan.TIER_RANK:
            plan.tier = plan.slug
        plan.is_free = bool(plan.price == 0 and plan.price is not None)
        if self.plan_action == 'draft':
            plan.is_draft = True
            plan.is_active = False
        elif self.plan_action == 'publish':
            plan.is_draft = False
            plan.is_active = True
        elif not (self.instance and self.instance.pk):
            plan.is_draft = True
            plan.is_active = False
        if commit:
            plan.save()
            selected = list(self.cleaned_data.get('selected_features', []))
            selected_ids = {feature.pk for feature in selected}
            selectable = Feature.objects.filter(
                is_active=True,
                implementation_status__in=(Feature.STATUS_IMPLEMENTED, Feature.STATUS_PARTIAL),
            ).exclude(key='staff_limit').exclude(feature_type=Feature.TYPE_LIMIT).exclude(common_configuration__is_enabled=True)
            legacy_fields = set(selectable.exclude(legacy_plan_field='').exclude(legacy_plan_field__startswith='max_').values_list('legacy_plan_field', flat=True))
            for legacy_field in legacy_fields:
                if legacy_field.startswith('max_'):
                    continue
                setattr(plan, legacy_field, any(
                    feature.pk in selected_ids and feature.legacy_plan_field == legacy_field
                    for feature in selectable
                ))
            plan.feature_catalog_managed = True
            plan.save()
            previous_states = {
                ent.feature_id: ent.is_enabled
                for ent in PlanEntitlement.objects.filter(plan=plan, feature__in=selectable)
            }
            for feature in selectable:
                new_state = feature.pk in selected_ids
                PlanEntitlement.objects.update_or_create(
                    plan=plan,
                    feature=feature,
                    defaults={'is_enabled': new_state, 'value': {}},
                )
                old_state = previous_states.get(feature.pk)
                if old_state != new_state and (old_state is not None or new_state):
                    FeatureAccessAuditLog.objects.create(
                        scope=FeatureAccessAuditLog.SCOPE_PLAN,
                        feature=feature,
                        plan=plan,
                        action='plan_granted' if new_state else 'plan_revoked',
                        previous_state='Included' if old_state else 'Excluded',
                        new_state='Included' if new_state else 'Excluded',
                        reason=f'Plan "{plan.name or plan.slug or plan.pk}" updated.',
                    )
            for key, field_name in (
                ('member_limit', 'max_members'),
                ('book_limit', 'max_books'),
                ('book_copy_limit', 'max_book_copies'),
            ):
                feature = Feature.objects.filter(key=key, is_active=True).first()
                if feature:
                    PlanEntitlement.objects.update_or_create(
                        plan=plan,
                        feature=feature,
                        defaults={'is_enabled': True, 'value': {'limit': getattr(plan, field_name)}},
                    )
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
