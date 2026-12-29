"""
subscriptions/models.py
Dooars Granthika — Subscription module.

Models
------
Plan          — Created/managed by superuser only. Defines a subscription tier.
Subscription  — One per Library; tracks current plan, dates, and status.
Payment       — Immutable payment record for each checkout attempt.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

from accounts.models import Library


# ─────────────────────────────────────────────────────────────────────────────
# Plan  (superuser-managed)
# ─────────────────────────────────────────────────────────────────────────────

class Plan(models.Model):
    """
    A subscription plan, visible to all tenants.
    Only superusers / superadmins may create, edit, or delete plans.
    Enforce this at the view/admin layer (is_superuser check).
    """

    BILLING_MONTHLY = "monthly"
    BILLING_YEARLY  = "yearly"
    BILLING_CHOICES = [
        (BILLING_MONTHLY, "Monthly"),
        (BILLING_YEARLY,  "Yearly"),
    ]

    # Slugs used in code — change with caution.
    TIER_FREE       = "free"
    TIER_BASIC      = "basic"
    TIER_E          = "e"
    TIER_SILVER     = "silver"
    TIER_GOLD       = "gold"
    TIER_PRO        = "pro"
    TIER_PLUS       = "plus"
    TIER_PROPLUS    = "proplus"
    TIER_MAX        = "max"
    TIER_ENTERPRISE = "enterprise"

    TIER_CHOICES = [
        ("",              "Custom / Unranked"),
        (TIER_FREE,       "Free"),
        (TIER_BASIC,      "Basic"),
        (TIER_E,          "E"),
        (TIER_SILVER,     "Silver"),
        (TIER_GOLD,       "Gold"),
        (TIER_PRO,        "Pro"),
        (TIER_PLUS,       "Plus"),
        (TIER_PROPLUS,    "ProPlus"),
        (TIER_MAX,        "Max"),
        (TIER_ENTERPRISE, "Enterprise"),
    ]

    # Numeric rank — higher = higher tier. Never reorder or drop existing values.
    # Free = 0 (lowest); used for post-expiry fallback only.
    TIER_RANK: dict = {
        "free":       0,
        "basic":      1,
        "e":          2,
        "silver":     3,
        "gold":       4,
        "pro":        5,
        "plus":       6,
        "proplus":    7,
        "max":        8,
        "enterprise": 9,
    }

    # ── Identity ──────────────────────────────────────────────────────────
    name        = models.CharField(max_length=80, blank=True, default="")
    slug        = models.SlugField(max_length=80, blank=True, null=True, default=None)
    tier        = models.CharField(max_length=20, choices=TIER_CHOICES, blank=True, default="", db_index=True)
    tagline     = models.CharField(max_length=160, blank=True, help_text="One-line plan pitch shown on the Plans page.")
    description = models.TextField(blank=True)

    # ── Pricing ───────────────────────────────────────────────────────────
    price         = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, default=None, validators=[MinValueValidator(0)])
    billing_cycle = models.CharField(max_length=10, choices=BILLING_CHOICES, blank=True, default="")
    duration_days = models.PositiveIntegerField(null=True, blank=True, default=None, help_text="Subscription validity in days (30 = monthly, 365 = yearly).")
    is_free       = models.BooleanField(default=False, help_text="Free plan — no payment required; used as post-expiry fallback.")

    # ── Feature limits ────────────────────────────────────────────────────
    max_members    = models.PositiveIntegerField(null=True, blank=True, default=None, help_text="Max member registrations allowed. Leave blank for unlimited.")
    max_books      = models.PositiveIntegerField(null=True, blank=True, default=None, help_text="Max bibliographic Book records allowed. Leave blank for unlimited.")
    max_staff      = models.PositiveIntegerField(null=True, blank=True, default=None, help_text="Legacy field retained for existing records; staff limits are not supported.")
    max_book_copies = models.PositiveIntegerField(null=True, blank=True, default=None, help_text="Max total BookCopy records allowed. Leave blank for unlimited.")

    # ── Feature toggles ───────────────────────────────────────────────────
    allow_reports          = models.BooleanField(default=True)
    allow_export           = models.BooleanField(default=False)
    allow_sms              = models.BooleanField(default=False)
    allow_email_reminders  = models.BooleanField(default=True)
    allow_api_access       = models.BooleanField(default=False)
    allow_custom_branding  = models.BooleanField(default=False)
    allow_advance_booking  = models.BooleanField(default=False)
    allow_student_portal   = models.BooleanField(
        default=False,
        help_text="Institution only: Students get a dedicated login portal, email credentials, loan tracker & pre-booking.",
    )
    allow_teacher_portal   = models.BooleanField(
        default=False,
        help_text="Institution only: Teachers get a dedicated portal to create classrooms and upload study materials.",
    )
    allow_member_portal    = models.BooleanField(
        default=False,
        help_text="Rural/Urban libraries: Members get a portal to check library stock, rent status, time periods & pre-book books.",
    )
    priority_support       = models.BooleanField(default=False)

    # ── Display ───────────────────────────────────────────────────────────
    is_popular    = models.BooleanField(default=False, help_text="Highlight this plan as 'Most Popular'.")
    is_active     = models.BooleanField(default=False, help_text="Inactive plans are hidden from the Plans page.")
    display_order = models.PositiveIntegerField(default=0, help_text="Lower = shown first.")
    feature_catalog_managed = models.BooleanField(default=False)
    is_draft = models.BooleanField(default=True, db_index=True)

    # ── Audit ─────────────────────────────────────────────────────────────
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="created_plans",
        limit_choices_to={"is_superuser": True},
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering            = ["display_order", "price"]
        verbose_name        = "Plan"
        verbose_name_plural = "Plans"
        constraints = [
            models.UniqueConstraint(fields=["name"], condition=~models.Q(name=""), name="unique_nonblank_plan_name"),
            models.UniqueConstraint(fields=["slug"], condition=models.Q(slug__isnull=False) & ~models.Q(slug=""), name="unique_nonblank_plan_slug"),
        ]

    def __str__(self):
        if self.is_draft:
            label = "Draft"
        elif self.is_free:
            label = "Free"
        elif self.price is None:
            label = "Price not set"
        else:
            cycle = self.get_billing_cycle_display() or "billing not set"
            label = f"₹{self.price}/{cycle}"
        return f"{self.name} ({label})"

    def save(self, *args, **kwargs):
        if self.price is not None and Decimal(self.price) == Decimal("0"):
            self.is_free = True
        super().save(*args, **kwargs)

    @property
    def price_display(self) -> str:
        if self.is_free:
            return "Free"
        return "Not set" if self.price is None else f"₹{self.price:,.0f}"

    @property
    def duration_label(self) -> str:
        """Human-readable validity; free plans do not expire."""
        if self.duration_days is None:
            return "Not set"
        if self.is_free or self.tier == self.TIER_FREE:
            return "No expiry"
        return f"{self.duration_days} days"

    @property
    def tier_rank(self) -> int:
        """Integer rank for upgrade comparison. Higher = higher tier."""
        return self.TIER_RANK.get(self.tier, 0)

    def is_upgrade_from(self, other: "Plan") -> bool:
        """Return True if self is strictly higher tier than other."""
        if not self.tier or not other.tier:
            return True
        return self.tier_rank > other.tier_rank

    @property
    def feature_list(self) -> list[str]:
        """Convenience: returns human-readable feature strings for templates."""
        if self.feature_catalog_managed:
            enabled_entitlements = list(self.feature_entitlements.select_related("feature").filter(
                is_enabled=True, feature__is_active=True
            ).order_by("feature__group__sort_order", "feature__sort_order"))
            labels = [
                entitlement.feature.name
                for entitlement in enabled_entitlements
                if entitlement.feature.feature_type != Feature.TYPE_LIMIT
            ]
            common_labels = list(Feature.objects.filter(
                is_active=True,
                implementation_status__in=(Feature.STATUS_IMPLEMENTED, Feature.STATUS_PARTIAL),
                common_configuration__is_enabled=True,
            ).exclude(feature_type=Feature.TYPE_LIMIT).values_list("name", flat=True))
            labels = list(dict.fromkeys(labels + common_labels))
            limits = [
                f"Up to {entitlement.value.get('limit')} {entitlement.feature.name.removeprefix('Maximum ').lower()}"
                if entitlement.value.get('limit') is not None
                else f"Unlimited {entitlement.feature.name.removeprefix('Maximum ').lower()}"
                for entitlement in enabled_entitlements
                if entitlement.feature.feature_type == Feature.TYPE_LIMIT and isinstance(entitlement.value, dict)
            ]
            return limits + labels
        items = [
            f"Up to {self.max_members} members" if self.max_members is not None else "Unlimited members",
            f"Up to {self.max_books} book titles" if self.max_books is not None else "Unlimited book titles",
            f"Up to {self.max_book_copies} physical copies" if self.max_book_copies is not None else "Unlimited physical copies",
        ]
        toggles = {
            "Reports & Analytics":          self.allow_reports,
            "Data Export (CSV/PDF)":        self.allow_export,
            "SMS Reminders":                self.allow_sms,
            "Email Reminders":              self.allow_email_reminders,
            "API Access":                   self.allow_api_access,
            "Custom Branding":              self.allow_custom_branding,
            "Student Portal (Institution)": self.allow_student_portal,
            "Teacher Portal & Classrooms":  self.allow_teacher_portal,
            "Public Member Portal":         self.allow_member_portal,
            "Book Pre-Booking & Alerts":    self.allow_advance_booking,
            "Priority Support":             self.priority_support,
        }
        for label, enabled in toggles.items():
            if enabled:
                items.append(label)
        common_labels = Feature.objects.filter(
            is_active=True,
            implementation_status__in=(Feature.STATUS_IMPLEMENTED, Feature.STATUS_PARTIAL),
            common_configuration__is_enabled=True,
        ).exclude(feature_type=Feature.TYPE_LIMIT).values_list("name", flat=True)
        return list(dict.fromkeys(items + list(common_labels)))
    @property
    def active_subscription_count(self):
        try:
            return self.subscriptions.filter(
                status__in=(Subscription.STATUS_ACTIVE, Subscription.STATUS_TRIAL),
                expiry_date__gte=date.today(),
            ).count()
        except Exception:
            return 0
        
    @property
    def mrr(self):
        count = self.active_subscription_count
        if not count:
            return Decimal('0')
        price = self.price or Decimal('0')
        if self.billing_cycle == self.BILLING_YEARLY:
            return (price / 12) * count
        return price * count


class FeatureGroup(models.Model):
    key = models.SlugField(max_length=80, unique=True)
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name


class Feature(models.Model):
    TYPE_BOOLEAN = "boolean"
    TYPE_LIMIT = "limit"
    TYPE_CONFIGURABLE = "configurable"
    TYPE_CHOICES = [(TYPE_BOOLEAN, "Boolean"), (TYPE_LIMIT, "Limit"), (TYPE_CONFIGURABLE, "Configurable")]

    STATUS_IMPLEMENTED = "implemented"
    STATUS_PARTIAL = "partial"
    STATUS_PLANNED = "planned"
    STATUS_UNIMPLEMENTED = "unimplemented"
    STATUS_DEPRECATED = "deprecated"
    STATUS_CHOICES = [
        (STATUS_IMPLEMENTED, "Implemented"), (STATUS_PARTIAL, "Partially implemented"),
        (STATUS_PLANNED, "Planned"), (STATUS_UNIMPLEMENTED, "Unimplemented"),
        (STATUS_DEPRECATED, "Deprecated"),
    ]

    key = models.SlugField(max_length=100, unique=True)
    name = models.CharField(max_length=140)
    group = models.ForeignKey(FeatureGroup, on_delete=models.PROTECT, related_name="features")
    description = models.TextField()
    module = models.CharField(max_length=80)
    applicable_roles = models.JSONField(default=list, blank=True)
    feature_type = models.CharField(max_length=20, choices=TYPE_CHOICES, default=TYPE_BOOLEAN)
    implementation_status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_IMPLEMENTED)
    dependencies = models.ManyToManyField("self", symmetrical=False, blank=True, related_name="required_by")
    configuration_options = models.JSONField(default=dict, blank=True)
    default_enabled = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    is_globally_locked = models.BooleanField(default=False)
    global_lock_reason = models.CharField(max_length=255, blank=True, default="")
    legacy_plan_field = models.CharField(max_length=80, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["group__sort_order", "sort_order", "name"]

    def __str__(self):
        return f"{self.group.name}: {self.name}"


class PlanEntitlement(models.Model):
    plan = models.ForeignKey(Plan, on_delete=models.CASCADE, related_name="feature_entitlements")
    feature = models.ForeignKey(Feature, on_delete=models.PROTECT, related_name="plan_entitlements")
    is_enabled = models.BooleanField(default=False)
    value = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["feature__group__sort_order", "feature__sort_order"]
        constraints = [models.UniqueConstraint(fields=["plan", "feature"], name="unique_plan_feature_entitlement")]

    def __str__(self):
        return f"{self.plan.name} — {self.feature.key}"


class CommonFeature(models.Model):
    feature = models.OneToOneField(Feature, on_delete=models.PROTECT, related_name="common_configuration")
    is_enabled = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["feature__group__sort_order", "feature__sort_order"]

    def __str__(self):
        return f"Common to all plans: {self.feature.name}"


class LibraryFeatureSetting(models.Model):
    """A library's ON/OFF preference for a catalog feature.

    Plan eligibility and lock state are snapshots for the settings UI. Runtime
    authorization always recalculates plan eligibility so stale snapshots can
    never grant access after a downgrade or expiry.
    """

    library = models.ForeignKey(Library, on_delete=models.CASCADE, related_name="feature_settings")
    feature = models.ForeignKey(Feature, on_delete=models.CASCADE, related_name="library_settings")
    is_enabled = models.BooleanField(default=True)
    effective_enabled = models.BooleanField(default=False)
    plan_eligible = models.BooleanField(default=False)
    is_locked = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["feature__group__sort_order", "feature__sort_order", "feature__name"]
        constraints = [models.UniqueConstraint(fields=["library", "feature"], name="unique_library_feature_setting")]

    def __str__(self):
        return f"{self.library} — {self.feature.key}: {'on' if self.is_enabled else 'off'}"


class LibraryFeatureOverride(models.Model):
    """
    Company Super Admin institution-specific feature override (Priority 2).
    Overrides subscription plan entitlements while still bowing to global
    company restrictions (Priority 1).
    """

    MODE_INHERIT = "inherit"
    MODE_GRANT = "grant"
    MODE_LOCK = "lock"
    MODE_DISABLE = "disable"
    MODE_CHOICES = [
        (MODE_INHERIT, "Inherit from Plan"),
        (MODE_GRANT, "Enabled by Company (Custom Grant)"),
        (MODE_LOCK, "Locked by Company"),
        (MODE_DISABLE, "Disabled by Company"),
    ]

    library = models.ForeignKey(Library, on_delete=models.CASCADE, related_name="feature_overrides")
    feature = models.ForeignKey(Feature, on_delete=models.CASCADE, related_name="library_overrides")
    mode = models.CharField(max_length=20, choices=MODE_CHOICES, default=MODE_INHERIT, db_index=True)
    reason = models.CharField(max_length=255, blank=True, default="")
    updated_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="feature_overrides_updated"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["feature__group__sort_order", "feature__sort_order", "feature__name"]
        constraints = [
            models.UniqueConstraint(fields=["library", "feature"], name="unique_library_feature_override")
        ]

    def __str__(self):
        return f"{self.library} — {self.feature.key}: {self.mode}"


class FeatureAccessAuditLog(models.Model):
    """Immutable audit log for every feature permission, override, and toggle change."""

    SCOPE_GLOBAL = "global"
    SCOPE_PLAN = "plan"
    SCOPE_OVERRIDE = "override"
    SCOPE_ADMIN_TOGGLE = "library_toggle"
    SCOPE_CHOICES = [
        (SCOPE_GLOBAL, "Global Company Control"),
        (SCOPE_PLAN, "Subscription Plan Mapping"),
        (SCOPE_OVERRIDE, "Institution Company Override"),
        (SCOPE_ADMIN_TOGGLE, "Institution Admin Toggle"),
    ]

    scope = models.CharField(max_length=24, choices=SCOPE_CHOICES, db_index=True)
    feature = models.ForeignKey(Feature, on_delete=models.CASCADE, related_name="audit_logs")
    library = models.ForeignKey(
        Library, on_delete=models.SET_NULL, null=True, blank=True, related_name="feature_audit_logs"
    )
    plan = models.ForeignKey(
        Plan, on_delete=models.SET_NULL, null=True, blank=True, related_name="feature_audit_logs"
    )
    actor = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="feature_audit_logs"
    )
    action = models.CharField(max_length=64, db_index=True)
    previous_state = models.CharField(max_length=80, blank=True, default="")
    new_state = models.CharField(max_length=80, blank=True, default="")
    reason = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        target = self.library or self.plan or "Platform"
        return f"[{self.scope}] {target} / {self.feature.key}: {self.action}"

# ─────────────────────────────────────────────────────────────────────────────
# Subscription  (one per Library)
# ─────────────────────────────────────────────────────────────────────────────

class Subscription(models.Model):
    """
    Active subscription record for a Library.
    Replaces the inline Subscription model in accounts/models.py.
    """

    STATUS_ACTIVE    = "active"
    STATUS_EXPIRED   = "expired"
    STATUS_CANCELLED = "cancelled"
    STATUS_TRIAL     = "trial"

    STATUS_CHOICES = [
        (STATUS_ACTIVE,    "Active"),
        (STATUS_EXPIRED,   "Expired"),
        (STATUS_CANCELLED, "Cancelled"),
        (STATUS_TRIAL,     "Trial"),
    ]

    library     = models.OneToOneField(Library, on_delete=models.CASCADE, related_name="subscription_detail")
    plan        = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="subscriptions")
    status      = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_index=True)

    start_date  = models.DateField(default=date.today)
    expiry_date = models.DateField()

    # ── Trial tracking ────────────────────────────────────────────────────
    trial_used    = models.BooleanField(default=False, help_text="True once a trial has been started; never resets.")
    trial_ends_at = models.DateField(null=True, blank=True, help_text="Date the trial period ends.")

    # ── Renewal tracking ──────────────────────────────────────────────────
    auto_renew      = models.BooleanField(default=False)
    renewal_count   = models.PositiveIntegerField(default=0)
    last_renewed_at = models.DateTimeField(null=True, blank=True)

    # ── Notes ─────────────────────────────────────────────────────────────
    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering            = ["-created_at"]
        verbose_name        = "Subscription"
        verbose_name_plural = "Subscriptions"

    def __str__(self):
        return f"{self.library} → {self.plan} ({self.status})"

    # ── Computed helpers ──────────────────────────────────────────────────

    @property
    def is_active(self) -> bool:
        return self.status in (self.STATUS_ACTIVE, self.STATUS_TRIAL) and self.expiry_date >= date.today()

    @property
    def is_on_trial(self) -> bool:
        return self.status == self.STATUS_TRIAL and self.expiry_date >= date.today()

    @property
    def is_non_expiring(self) -> bool:
        return bool(
            self.plan
            and (
                self.plan.is_free
                or (self.plan.price is not None and self.plan.price == Decimal("0"))
                or (self.plan.tier == Plan.TIER_FREE and (self.plan.price is None or self.plan.price == Decimal("0")))
            )
        )

    @property
    def days_remaining(self) -> int | None:
        if self.is_non_expiring:
            return None
        return max(0, (self.expiry_date - date.today()).days)

    @property
    def is_expiring_soon(self) -> bool:
        """True if active/trial subscription expires within 7 days."""
        if self.is_non_expiring:
            return False
        return self.is_active and 0 < self.days_remaining <= 7

    # ── Lifecycle methods ─────────────────────────────────────────────────

    def _sync_accounts_subscription(self) -> None:
        """Keep legacy accounts.Subscription mirrored with subscriptions.Subscription."""
        try:
            from accounts.models import Subscription as AccSub
            valid_plans = {c[0] for c in AccSub.PLAN_CHOICES}
            is_free_plan = bool(self.plan and (self.plan.is_free or self.plan.tier == Plan.TIER_FREE))
            mapped_plan = "free" if is_free_plan else (
                self.plan.tier if self.plan and self.plan.tier in valid_plans else "basic"
            )
            AccSub.objects.update_or_create(
                library=self.library,
                defaults={
                    "plan":        mapped_plan,
                    "start_date":  self.start_date,
                    "expiry_date": self.expiry_date,
                    "is_active":   (not is_free_plan) and self.status in (self.STATUS_ACTIVE, self.STATUS_TRIAL),
                },
            )
        except Exception:
            pass

    def activate_trial(self, plan: Plan, trial_days: int = 14) -> None:
        """
        Start a free trial on the given plan.
        May only be called once per library (trial_used guards this).
        Caller must check trial_used before calling.
        """
        if not plan.is_active or plan.is_draft:
            raise ValueError("A draft or inactive plan cannot be assigned to a subscription.")
        self.plan          = plan
        self.status        = self.STATUS_TRIAL
        self.start_date    = date.today()
        self.expiry_date   = date.today() + timedelta(days=trial_days)
        self.trial_used    = True
        self.trial_ends_at = self.expiry_date
        self.save()
        self._sync_accounts_subscription()

    def expire_to_free(self, *, free_plan: Plan | None = None, reason: str = "") -> bool:
        """
        Mark an expired paid/trial subscription as Expired, preserve its history,
        and automatically demote the library to the active zero-price (₹0) plan.
        Returns True if downgraded to a ₹0 plan, False otherwise.
        Idempotent and atomic per library.
        """
        import logging
        from django.db import transaction as db_txn

        logger = logging.getLogger("subscriptions")
        today = date.today()

        with db_txn.atomic():
            locked = (
                Subscription.objects.select_for_update()
                .select_related("plan", "library")
                .get(pk=self.pk)
            )
            if locked.is_non_expiring:
                return False
            if locked.expiry_date >= today and locked.status in (self.STATUS_ACTIVE, self.STATUS_TRIAL):
                return False

            old_plan = locked.plan
            old_status = locked.status
            old_start = locked.start_date
            old_expiry = locked.expiry_date
            old_renewals = locked.renewal_count

            # Step 1: Mark expired paid subscription status as Expired first.
            if locked.status != self.STATUS_EXPIRED:
                locked.status = self.STATUS_EXPIRED
                locked.save(update_fields=["status", "updated_at"])

            # Step 2: Locate the existing published ₹0 plan without creating any new plan.
            target_plan = free_plan or get_default_free_plan()
            if (
                target_plan is None
                or not target_plan.is_active
                or target_plan.is_draft
                or not (
                    target_plan.is_free
                    or (target_plan.price is not None and Decimal(target_plan.price) == Decimal("0"))
                )
            ):
                logger.error(
                    "Subscription expiry downgrade skipped for library #%s (%s), subscription #%s (%s): "
                    "no published active zero-price (₹0) plan exists in database.",
                    locked.library_id,
                    locked.library.library_name,
                    locked.pk,
                    old_plan.name if old_plan else "Unknown",
                )
                locked._sync_accounts_subscription()
                self.status = locked.status
                return False

            # Step 3: Preserve expired paid subscription snapshot cleanly without duplicates.
            history_exists = SubscriptionHistory.objects.filter(
                subscription=locked,
                previous_plan=old_plan,
                period_start=old_start,
                period_end=old_expiry,
                event_type=SubscriptionHistory.EVENT_EXPIRED_DOWNGRADE,
            ).exists()
            if not history_exists:
                SubscriptionHistory.objects.create(
                    library=locked.library,
                    subscription=locked,
                    previous_plan=old_plan,
                    previous_plan_name=(old_plan.name or old_plan.slug or "Paid Plan")[:120],
                    previous_plan_price=old_plan.price,
                    new_plan=target_plan,
                    new_plan_name=(target_plan.name or target_plan.slug or "Zero-Price Plan")[:120],
                    previous_status=Subscription.STATUS_EXPIRED,
                    resulting_status=Subscription.STATUS_ACTIVE,
                    event_type=SubscriptionHistory.EVENT_EXPIRED_DOWNGRADE,
                    period_start=old_start,
                    period_end=old_expiry,
                    renewal_count=old_renewals,
                    notes=reason or (
                        f"Paid subscription ({old_plan.name}) expired on {old_expiry.isoformat()} "
                        f"(prior status: {old_status}); automatically downgraded to {target_plan.name}."
                    ),
                )

            # Step 4: Demote current subscription to the ₹0 plan as Active.
            locked.plan = target_plan
            locked.status = self.STATUS_ACTIVE
            locked.start_date = today
            locked.expiry_date = today + timedelta(days=36500)
            locked.save(update_fields=["plan", "status", "start_date", "expiry_date", "updated_at"])
            locked._sync_accounts_subscription()

            self.plan = locked.plan
            self.status = locked.status
            self.start_date = locked.start_date
            self.expiry_date = locked.expiry_date

        # Best-effort audit & tenant notification outside critical lock
        try:
            from superuser.models import ActivityLog
            ActivityLog.log(
                action="subscription_expired_downgraded",
                library=locked.library,
                model_name="Subscription",
                object_id=locked.pk,
                notes=f"Expired plan '{old_plan.name}' ({old_expiry}) downgraded automatically to '{target_plan.name}'.",
            )
        except Exception:
            pass
        try:
            from dashboards.models import LibraryNotification
            if not history_exists:
                LibraryNotification.objects.create(
                    library=locked.library,
                    title=f"Subscription Expired — Moved to {target_plan.name}"[:180],
                    message=(
                        f"Your paid plan ({old_plan.name}) expired on {old_expiry.strftime('%d %b %Y')}. "
                        f"Your library has been moved to {target_plan.name}. Upgrade anytime from Subscription Plans."
                    ),
                )
        except Exception:
            pass

        return True

    def activate(self, plan: Plan) -> None:
        """
        User-initiated plan switch: upgrade or same-tier renewal.

        Rules:
        - Same tier → renewal (always allowed).
        - Higher tier → upgrade (always allowed).
        - Switching from a ₹0 / free plan to any paid plan is always allowed.
        - Lower tier → raises ValueError (user can never downgrade).

        Note: expiry-driven fallback to zero-price plan uses expire_to_free(), not this method.
        """
        if not plan.is_active or plan.is_draft:
            raise ValueError("A draft or inactive plan cannot be assigned to a subscription.")
        if plan.duration_days is None or plan.duration_days <= 0:
            raise ValueError("A published plan must have a positive duration.")
        if (
            not self.is_non_expiring
            and plan.tier
            and self.plan.tier
            and plan.tier_rank < self.plan.tier_rank
        ):
            raise ValueError(
                f"Downgrade not allowed: cannot move from "
                f"'{self.plan.tier}' (rank {self.plan.tier_rank}) "
                f"to '{plan.tier}' (rank {plan.tier_rank})."
            )
        self.plan        = plan
        self.status      = self.STATUS_ACTIVE
        self.start_date  = date.today()
        self.expiry_date = date.today() + timedelta(days=plan.duration_days)
        self.renewal_count  += 1
        self.last_renewed_at = timezone.now()
        self.save()
        self._sync_accounts_subscription()


class SubscriptionHistory(models.Model):
    """
    Immutable lifecycle history for Subscription transitions (e.g. automatic
    downgrade to zero-price plan on expiry, preserving prior paid subscription details).
    """

    EVENT_EXPIRED_DOWNGRADE = "expired_downgrade"
    EVENT_UPGRADE = "upgrade"
    EVENT_RENEWAL = "renewal"
    EVENT_CHOICES = [
        (EVENT_EXPIRED_DOWNGRADE, "Expired & Downgraded to Zero-Price Plan"),
        (EVENT_UPGRADE, "Plan Upgrade"),
        (EVENT_RENEWAL, "Plan Renewal"),
    ]

    library = models.ForeignKey(Library, on_delete=models.CASCADE, related_name="subscription_history")
    subscription = models.ForeignKey(
        Subscription, on_delete=models.SET_NULL, null=True, blank=True, related_name="history_entries"
    )
    previous_plan = models.ForeignKey(
        Plan, on_delete=models.SET_NULL, null=True, blank=True, related_name="expired_history_entries"
    )
    previous_plan_name = models.CharField(max_length=120)
    previous_plan_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    new_plan = models.ForeignKey(
        Plan, on_delete=models.SET_NULL, null=True, blank=True, related_name="downgraded_to_history_entries"
    )
    new_plan_name = models.CharField(max_length=120)
    previous_status = models.CharField(max_length=20, default=Subscription.STATUS_EXPIRED)
    resulting_status = models.CharField(max_length=20, default=Subscription.STATUS_ACTIVE)
    event_type = models.CharField(max_length=30, choices=EVENT_CHOICES, default=EVENT_EXPIRED_DOWNGRADE, db_index=True)
    period_start = models.DateField()
    period_end = models.DateField()
    renewal_count = models.PositiveIntegerField(default=0)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Subscription History"
        verbose_name_plural = "Subscription Histories"
        constraints = [
            models.UniqueConstraint(
                fields=["subscription", "previous_plan", "period_start", "period_end", "event_type"],
                name="uniq_sub_history_expiry_event",
            ),
        ]

    def __str__(self):
        return f"{self.library} — {self.previous_plan_name} → {self.new_plan_name} ({self.event_type})"


# ─────────────────────────────────────────────────────────────────────────────
# Payment
# ─────────────────────────────────────────────────────────────────────────────

class Payment(models.Model):
    """
    Immutable record of each payment attempt.
    STATUS_SUCCESS → triggers Subscription.activate().
    """

    STATUS_PENDING  = "pending"
    STATUS_SUCCESS  = "success"
    STATUS_FAILED   = "failed"
    STATUS_REFUNDED = "refunded"

    STATUS_CHOICES = [
        (STATUS_PENDING,  "Pending"),
        (STATUS_SUCCESS,  "Success"),
        (STATUS_FAILED,   "Failed"),
        (STATUS_REFUNDED, "Refunded"),
    ]

    METHOD_RAZORPAY = "razorpay"
    METHOD_STRIPE   = "stripe"
    METHOD_UPI      = "upi"
    METHOD_MANUAL   = "manual"

    METHOD_CHOICES = [
        (METHOD_RAZORPAY, "Razorpay"),
        (METHOD_STRIPE,   "Stripe"),
        (METHOD_UPI,      "UPI"),
        (METHOD_MANUAL,   "Manual / Offline"),
    ]

    # ── Identity ──────────────────────────────────────────────────────────
    payment_id     = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    library        = models.ForeignKey(Library, on_delete=models.CASCADE, related_name="subscription_payments")
    plan           = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="subscription_payments")
    subscription   = models.ForeignKey(Subscription, on_delete=models.SET_NULL, null=True, blank=True, related_name="subscription_payments")

    # ── Amount & gateway ──────────────────────────────────────────────────
    amount          = models.DecimalField(max_digits=10, decimal_places=2)
    currency        = models.CharField(max_length=5, default="INR")
    payment_method  = models.CharField(max_length=20, choices=METHOD_CHOICES, default=METHOD_RAZORPAY)
    status          = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)

    # ── Gateway refs ──────────────────────────────────────────────────────
    gateway_order_id   = models.CharField(max_length=120, blank=True)
    gateway_payment_id = models.CharField(max_length=120, blank=True)
    gateway_signature  = models.CharField(max_length=255, blank=True)
    gateway_response   = models.JSONField(default=dict, blank=True)

    # ── Audit ─────────────────────────────────────────────────────────────
    initiated_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="payments_initiated")
    paid_at      = models.DateTimeField(null=True, blank=True)
    notes        = models.TextField(blank=True)
    created_at   = models.DateTimeField(auto_now_add=True)
    updated_at   = models.DateTimeField(auto_now=True)

    class Meta:
        ordering            = ["-created_at"]
        verbose_name        = "Payment"
        verbose_name_plural = "Payments"

    def __str__(self):
        return f"Payment {self.payment_id} — {self.library} ({self.status})"

    def mark_success(self) -> None:
        """Atomically mark payment as successful, activate the subscription, and record BillingTransaction."""
        from django.db import transaction as db_txn
        with db_txn.atomic():
            locked = Payment.objects.select_for_update().get(pk=self.pk)
            if locked.status != self.STATUS_PENDING:
                self.status = locked.status
                self.paid_at = locked.paid_at
                self.subscription = locked.subscription
                return
            locked.status  = self.STATUS_SUCCESS
            locked.paid_at = timezone.now()
            locked.save(update_fields=["status", "paid_at", "updated_at"])
            sub, _ = Subscription.objects.get_or_create(
                library=locked.library,
                defaults={"plan": locked.plan, "expiry_date": date.today() + timedelta(days=locked.plan.duration_days)},
            )
            sub.activate(locked.plan)
            locked.subscription = sub
            locked.save(update_fields=["subscription"])
            self.status = locked.status
            self.paid_at = locked.paid_at
            self.subscription = sub

            try:
                from superuser.models import BillingTransaction
                ref = f"SUB-{locked.payment_id.hex[:12].upper()}"
                if not BillingTransaction.objects.filter(reference=ref).exists():
                    acc_sub = getattr(locked.library, "subscription", None)
                    BillingTransaction.objects.create(
                        library=locked.library,
                        accounts_subscription=acc_sub,
                        plan_name=locked.plan.slug,
                        library_name=locked.library.library_name,
                        reference=ref,
                        status=BillingTransaction.STATUS_PAID,
                        type=BillingTransaction.TYPE_UPGRADE if sub.renewal_count > 1 else BillingTransaction.TYPE_INITIAL,
                        amount=locked.amount,
                        currency=locked.currency,
                        gateway=locked.get_payment_method_display(),
                        gateway_reference=locked.gateway_payment_id or locked.gateway_order_id,
                        payment_method=locked.payment_method,
                        subtotal=locked.amount,
                        net_amount=locked.amount,
                        period_start=sub.start_date,
                        period_end=sub.expiry_date,
                    )
            except Exception:
                import logging
                logging.getLogger(__name__).exception("BillingTransaction sync failed for payment %s", locked.pk)

    def mark_failed(self, notes: str = "") -> None:
        from django.db import transaction as db_txn
        with db_txn.atomic():
            locked = Payment.objects.select_for_update().get(pk=self.pk)
            if locked.status == self.STATUS_PENDING:
                locked.status = self.STATUS_FAILED
                if notes:
                    locked.notes = notes
                locked.save(update_fields=["status", "notes", "updated_at"])
            self.status = locked.status
            self.notes = locked.notes



def get_default_free_plan() -> Plan | None:
    """
    Return the active published zero-price (₹0) Plan following the existing
    default free plan configuration, or None if none is configured.
    Never hardcodes plan names and never matches plans with price > 0.
    """
    from django.db.models import Q
    return (
        Plan.objects.filter(is_active=True, is_draft=False)
        .filter(Q(price=Decimal("0")) | Q(is_free=True, price__isnull=True))
        .order_by("display_order", "id")
        .first()
    )


def ensure_library_free_subscription(
    library: Library | None,
    free_plan: Plan | None = None,
) -> Subscription | None:
    """
    Assign *library* to the published zero-price/free plan if it has no
    Subscription yet, or demote an expired paid subscription to it.
    Never overrides an active/trial paid subscription.
    """
    if library is None:
        return None
    target_plan = free_plan or get_default_free_plan()
    if target_plan is None or not target_plan.is_active or target_plan.is_draft:
        return None
    is_target_free = bool(
        target_plan.is_free
        or (target_plan.price is not None and target_plan.price == Decimal("0"))
    )
    if not is_target_free:
        return None

    today = date.today()
    far_expiry = today + timedelta(days=36500)
    sub = Subscription.objects.select_related("plan").filter(library=library).first()
    if sub is None:
        sub, created = Subscription.objects.get_or_create(
            library=library,
            defaults={
                "plan": target_plan,
                "status": Subscription.STATUS_ACTIVE,
                "start_date": today,
                "expiry_date": far_expiry,
            },
        )
        if created:
            sub._sync_accounts_subscription()
        return sub

    has_live_published_plan = bool(
        sub.is_active and sub.plan and sub.plan.is_active and not sub.plan.is_draft
    )
    if has_live_published_plan:
        return sub

    if not sub.is_non_expiring and sub.expiry_date < today and sub.status in (
        Subscription.STATUS_ACTIVE,
        Subscription.STATUS_TRIAL,
        Subscription.STATUS_EXPIRED,
    ):
        sub.expire_to_free(free_plan=target_plan)
        sub.refresh_from_db()
        return sub

    if sub.status == Subscription.STATUS_CANCELLED:
        return sub

    sub.plan = target_plan
    sub.status = Subscription.STATUS_ACTIVE
    sub.start_date = today
    sub.expiry_date = far_expiry
    sub.save()
    sub._sync_accounts_subscription()
    return sub


def assign_free_plan_to_unsubscribed_libraries(free_plan: Plan | None = None) -> int:
    """
    Auto-enroll unsubscribed libraries (and downgrade any previously expired
    paid libraries awaiting a ₹0 plan) into the published ₹0 plan.
    """
    target_plan = free_plan or get_default_free_plan()
    if target_plan is None or not target_plan.is_active or target_plan.is_draft:
        return 0
    assigned = 0
    for lib in Library.objects.all().iterator():
        sub = ensure_library_free_subscription(lib, free_plan=target_plan)
        if sub is not None and sub.plan_id == target_plan.pk:
            assigned += 1
    return assigned


def process_expired_subscriptions(library: Library | None = None) -> dict[str, int]:
    """
    Evaluate all expired paid/trial subscriptions (or a single library when supplied),
    mark them Expired, preserve history, and demote them to the ₹0 plan.
    Each library is processed independently with idempotent atomic locking.
    """
    import logging

    logger = logging.getLogger("subscriptions")
    today = date.today()
    qs = Subscription.objects.select_related("plan", "library").filter(
        expiry_date__lt=today,
        status__in=(
            Subscription.STATUS_ACTIVE,
            Subscription.STATUS_TRIAL,
            Subscription.STATUS_EXPIRED,
        ),
    )
    if library is not None:
        qs = qs.filter(library=library)

    stats = {"checked": 0, "downgraded": 0, "missing_free_plan": 0, "errors": 0}
    free_plan = get_default_free_plan()

    for sub in qs.iterator():
        if sub.is_non_expiring:
            continue
        stats["checked"] += 1
        try:
            demoted = sub.expire_to_free(free_plan=free_plan)
            if demoted:
                stats["downgraded"] += 1
            elif free_plan is None:
                stats["missing_free_plan"] += 1
        except Exception:
            stats["errors"] += 1
            logger.exception(
                "Error processing expired subscription #%s for library #%s",
                sub.pk,
                sub.library_id,
            )
    return stats
