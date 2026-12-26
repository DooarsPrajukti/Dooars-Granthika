"""
subscriptions/features.py
=========================
Centralized plan-feature and institution-type gating helpers.

Business rules
--------------
1. Superuser designs each Plan's feature toggles (`allow_student_portal`,
   `allow_teacher_portal`, `allow_member_portal`, `allow_advance_booking`, etc.).
2. Basic / Free plans keep portals disabled unless Superuser explicitly enables them.
3. Student Portal and Teacher Portal + Classrooms apply ONLY to
   `Library.institute_type == "Institution"` (never Rural or Urban libraries).
4. Member Portal applies to Rural and Urban public libraries
   (`government_rural`, `government_urban`).
5. Book Pre-Booking applies to both Institution Students and Rural/Urban
   Members whenever the library's active plan enables `allow_advance_booking`
   (and the corresponding portal is active).
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Optional

from django.utils import timezone

from accounts.models import Library


PUBLIC_LIBRARY_TYPES = ("government_rural", "government_urban")


def is_institution_library(library: Optional[Library]) -> bool:
    return bool(library and library.is_academic_institution)


def is_public_library(library: Optional[Library]) -> bool:
    return bool(library and not library.is_academic_institution)


def company_plans_configured() -> bool:
    """
    Return True once the company has at least one published active plan.
    Unpublished drafts or inactive plans do not lock libraries out before
    a live plan exists.
    """
    from subscriptions.models import Plan
    return Plan.objects.filter(is_active=True, is_draft=False).exists()


def get_active_plan(library: Optional[Library]):
    """
    Return the active `subscriptions.Plan` for *library*, or None if expired/missing.
    If the library has no Subscription row yet and the company has published a
    zero-cost/free plan, that free plan governs the library automatically.
    Expired or inactive paid subscriptions never fall back to a paid plan.
    """
    if library is None:
        return None

    from subscriptions.models import Subscription, get_default_free_plan

    sub = None
    try:
        sub = library.subscription_detail
    except Subscription.DoesNotExist:
        sub = None
    except Exception:
        sub = None

    if sub is None:
        return get_default_free_plan()

    if sub.is_active and sub.plan and sub.plan.is_active and not sub.plan.is_draft:
        return sub.plan
    return None


def library_has_active_subscription(library: Optional[Library]) -> bool:
    """
    Return True before any published company plan exists (unrestricted mode),
    or when the library holds an active, non-expired subscription linked to an
    active published Plan.
    """
    if library is None:
        return False
    if not company_plans_configured():
        return True
    return get_active_plan(library) is not None


def library_has_feature(library: Optional[Library], feature: str, _visited=None, _ignore_user_setting=False) -> bool:
    """
    Check feature access against the library's current active Plan. Missing
    subscription state fails closed.
    """
    if library is None:
        return False

    if _visited is None:
        _visited = set()

    aliases = {
        "student_portal": "student_portal",
        "teacher_portal": "teacher_portal",
        "member_portal": "member_portal",
        "advance_booking": "advance_booking",
        "prebooking": "advance_booking",
        "reports": "reports",
        "export": "data_export",
        "sms": "sms_notifications",
        "email_reminders": "email_reminders",
        "api_access": "api_access",
        "custom_branding": "custom_branding",
        "priority_support": "priority_support",
    }
    key = aliases.get(feature, feature)
    if key in _visited:
        return False
    visited = set(_visited)
    visited.add(key)
    from subscriptions.models import Feature

    try:
        catalog_feature = Feature.objects.get(key=key, is_active=True)
    except Feature.DoesNotExist:
        return False

    if catalog_feature.implementation_status not in (Feature.STATUS_IMPLEMENTED, Feature.STATUS_PARTIAL):
        return False

    # Before the company creates its first plan, implemented capabilities are
    # available without subscription, role, or per-library toggle restrictions.
    # Planned/deprecated capabilities stay unavailable (for example SMS until
    # provider credentials exist).
    if not company_plans_configured():
        _save_feature_lock_state(library, catalog_feature, True, effective=True)
        return True

    plan = get_active_plan(library)
    if plan is None:
        _save_feature_lock_state(library, catalog_feature, False)
        return False

    from subscriptions.models import CommonFeature
    common_enabled = CommonFeature.objects.filter(feature=catalog_feature, is_enabled=True).exists()

    role_eligible = True
    if key in {"student_portal", "student_dashboard", "student_profile", "student_book_catalog",
               "student_book_details", "student_borrowed_books", "student_book_requests",
               "student_prebooking", "student_renewals", "student_fines", "student_payment_history",
               "student_notifications"} and not is_institution_library(library):
        role_eligible = False
    if key in {"teacher_portal", "teacher_dashboard", "teacher_profile", "teacher_book_catalog",
               "teacher_borrowing", "teacher_classrooms", "teacher_study_materials"} and not is_institution_library(library):
        role_eligible = False
    if key in {"member_portal", "member_dashboard", "member_profile", "member_book_catalog",
               "member_borrowing_history", "member_book_requests", "member_prebooking",
               "member_renewals", "member_fines", "member_payment_history", "member_notifications"} and not is_public_library(library):
        role_eligible = False

    if common_enabled:
        enabled = True
    elif plan.feature_catalog_managed:
        entitlement = plan.feature_entitlements.filter(feature=catalog_feature).only("is_enabled").first()
        enabled = bool(entitlement and entitlement.is_enabled)
    else:
        # Existing plans remain on their exact legacy configuration until a Super Admin
        # reviews and saves the granular catalog selection for that plan.
        enabled = (
            bool(getattr(plan, catalog_feature.legacy_plan_field, False))
            if catalog_feature.legacy_plan_field else True
        )

    plan_eligible = bool(enabled and role_eligible)
    for dependency in catalog_feature.dependencies.all():
        if dependency.key != key and not library_has_feature(
            library, dependency.key, visited, _ignore_user_setting=True
        ):
            plan_eligible = False
            break

    if not plan_eligible:
        _save_feature_lock_state(library, catalog_feature, False, effective=False)
        return False
    if _ignore_user_setting:
        return True
    from subscriptions.models import LibraryFeatureSetting
    setting = LibraryFeatureSetting.objects.filter(library=library, feature=catalog_feature).only(
        "id", "is_enabled", "plan_eligible", "is_locked", "effective_enabled"
    ).first()
    effective = setting is None or setting.is_enabled
    if effective:
        for dependency in catalog_feature.dependencies.all():
            if dependency.key != key and not library_has_feature(library, dependency.key, visited):
                effective = False
                break
    _save_feature_lock_state(library, catalog_feature, plan_eligible, effective=effective, existing_setting=setting)
    return effective


def _save_feature_lock_state(library, feature, eligible: bool, effective: Optional[bool] = None, existing_setting=None) -> None:
    """Persist computed plan eligibility/lock state only when rows actually change."""
    from django.db import IntegrityError
    from subscriptions.models import LibraryFeatureSetting

    setting = existing_setting or LibraryFeatureSetting.objects.filter(
        library=library, feature=feature
    ).only("id", "is_enabled", "plan_eligible", "is_locked", "effective_enabled").first()

    eligible_bool = bool(eligible)
    if setting is None:
        eff_bool = eligible_bool if effective is None else bool(effective)
        try:
            LibraryFeatureSetting.objects.create(
                library=library,
                feature=feature,
                is_enabled=True,
                effective_enabled=eff_bool,
                plan_eligible=eligible_bool,
                is_locked=not eligible_bool,
            )
            return
        except IntegrityError:
            setting = LibraryFeatureSetting.objects.filter(
                library=library, feature=feature
            ).only("id", "is_enabled", "plan_eligible", "is_locked", "effective_enabled").first()
            if setting is None:
                return

    eff_bool = bool(eligible_bool and setting.is_enabled) if effective is None else bool(effective)
    if (
        setting.plan_eligible != eligible_bool
        or setting.is_locked == eligible_bool
        or setting.effective_enabled != eff_bool
    ):
        setting.plan_eligible = eligible_bool
        setting.is_locked = not eligible_bool
        setting.effective_enabled = eff_bool
        setting.save(update_fields=["plan_eligible", "is_locked", "effective_enabled", "updated_at"])


def sync_library_feature_settings(library: Optional[Library]) -> list[dict]:
    """Return the full registry with persisted effective/locked state for settings UI."""
    if library is None:
        return []
    from subscriptions.models import Feature, LibraryFeatureSetting

    features = list(Feature.objects.filter(is_active=True).select_related("group").prefetch_related("dependencies"))
    settings_by_feature = {
        setting.feature_id: setting
        for setting in LibraryFeatureSetting.objects.filter(library=library, feature__in=features)
    }
    unrestricted = not company_plans_configured()
    if unrestricted:
        to_create = []
        to_update = []
        now = timezone.now()
        for feature in features:
            if feature.implementation_status not in (Feature.STATUS_IMPLEMENTED, Feature.STATUS_PARTIAL):
                continue
            existing = settings_by_feature.get(feature.pk)
            if existing is None:
                new_setting = LibraryFeatureSetting(
                    library=library,
                    feature=feature,
                    is_enabled=True,
                    effective_enabled=True,
                    plan_eligible=True,
                    is_locked=False,
                )
                to_create.append(new_setting)
                settings_by_feature[feature.pk] = new_setting
            elif (
                not existing.is_enabled
                or not existing.effective_enabled
                or not existing.plan_eligible
                or existing.is_locked
            ):
                existing.is_enabled = True
                existing.effective_enabled = True
                existing.plan_eligible = True
                existing.is_locked = False
                existing.updated_at = now
                to_update.append(existing)
        if to_create:
            LibraryFeatureSetting.objects.bulk_create(to_create, ignore_conflicts=True)
            settings_by_feature = {
                setting.feature_id: setting
                for setting in LibraryFeatureSetting.objects.filter(library=library, feature__in=features)
            }
        if to_update:
            LibraryFeatureSetting.objects.bulk_update(
                to_update,
                ["is_enabled", "effective_enabled", "plan_eligible", "is_locked", "updated_at"],
            )
    else:
        for feature in features:
            library_has_feature(library, feature.key)
        settings_by_feature = {
            setting.feature_id: setting
            for setting in LibraryFeatureSetting.objects.filter(library=library, feature__in=features)
        }
    return [
        {
            "feature": feature,
            "setting": settings_by_feature.get(feature.pk),
            "eligible": bool(settings_by_feature.get(feature.pk) and settings_by_feature[feature.pk].plan_eligible),
            "locked": bool(not settings_by_feature.get(feature.pk) or settings_by_feature[feature.pk].is_locked),
            "enabled": bool(settings_by_feature.get(feature.pk) and settings_by_feature[feature.pk].is_enabled),
            "effective_enabled": bool(settings_by_feature.get(feature.pk) and settings_by_feature[feature.pk].effective_enabled),
        }
        for feature in features
    ]


PLAN_LIMIT_FEATURES = {
    "members": ("member_limit", "max_members"),
    "books": ("book_limit", "max_books"),
    "book_copies": ("book_copy_limit", "max_book_copies"),
}


def get_plan_limit(plan, resource: str):
    """Return a configured numeric quota or None for an explicitly unlimited quota."""
    entitlement_key, legacy_field = PLAN_LIMIT_FEATURES[resource]
    if not plan.feature_catalog_managed:
        return getattr(plan, legacy_field)
    entitlement = plan.feature_entitlements.filter(feature__key=entitlement_key).first()
    if entitlement is None or not entitlement.is_enabled:
        return 0
    value = entitlement.value if isinstance(entitlement.value, dict) else {}
    return value.get("limit")


def check_library_quota(library: Optional[Library], resource: str, adding: int = 1) -> tuple[bool, Optional[str]]:
    """
    Check resource limits (`members`, `books`, `book_copies`) against the library's active Plan.
    Uses the library's active plan and active-member count. Missing subscription
    state or a reached limit returns `(False, error_message)`.
    """
    if library is None:
        return False, "No library associated with this account."
    if not company_plans_configured():
        return True, None
    plan = get_active_plan(library)
    if plan is None:
        return False, "Your library does not have an active subscription plan. Please choose a plan to continue."

    adding = max(0, int(adding))
    if resource == "members":
        from members.models import Member
        current = Member.objects.filter(owner=library.user, status="active").count()
        limit = get_plan_limit(plan, "members")
        if limit is not None and current + adding > limit:
            return False, (
                f"Member limit reached ({current}/{limit}) for the {plan.name} plan. "
                "Please upgrade your subscription to add more members."
            )
    elif resource == "books":
        from books.models import Book
        current = Book.objects.filter(owner=library.user).count()
        limit = get_plan_limit(plan, "books")
        if limit is not None and current + adding > limit:
            return False, (
                f"Book title limit reached ({current}/{limit}) for the {plan.name} plan. "
                "Please upgrade your subscription to add more books."
            )
    elif resource == "book_copies":
        from books.models import BookCopy
        current = BookCopy.objects.filter(book__owner=library.user).count()
        limit = get_plan_limit(plan, "book_copies")
        if limit is not None and current + adding > limit:
            return False, (
                f"Physical book copy limit reached ({current}/{limit}) for the {plan.name} plan. "
                "Please upgrade your subscription to add more copies."
            )
    return True, None


@contextmanager
def member_capacity_lock(library: Optional[Library], adding: int = 1):
    """Lock a tenant and its current subscription while creating/activating members.

    Callers must keep the yielded context around the write. All member-creation
    paths use the library row as a tenant-scoped mutex, then re-read the active
    subscription and active-member count while holding that lock.
    """
    from django.db import connection, transaction
    from django.db.models import F
    from subscriptions.models import Subscription

    if library is None:
        raise ValueError("No library associated with this account.")
    with transaction.atomic():
        if connection.vendor == "sqlite":
            # SQLite ignores SELECT FOR UPDATE. A no-op write acquires its
            # database write lock before the quota read, serializing writers.
            updated = Library.objects.filter(pk=library.pk).update(library_name=F("library_name"))
            if not updated:
                raise ValueError("No library associated with this account.")
            locked_library = Library.objects.select_related("user").get(pk=library.pk)
        else:
            locked_library = Library.objects.select_for_update().select_related("user").get(pk=library.pk)
        if not company_plans_configured():
            yield locked_library
            return
        from subscriptions.models import ensure_library_free_subscription
        try:
            Subscription.objects.select_for_update().get(library_id=locked_library.pk)
        except Subscription.DoesNotExist:
            if ensure_library_free_subscription(locked_library) is None:
                raise ValueError("Your library does not have an active subscription plan.")
        allowed, error = check_library_quota(locked_library, "members", adding)
        if not allowed:
            raise ValueError(error)
        yield locked_library


def role_has_portal_access(library: Optional[Library], role: str) -> bool:
    """Return True if a member with *role* in *library* is eligible for portal login."""
    if role == "student":
        return library_has_feature(library, "student_portal")
    if role == "teacher":
        return library_has_feature(library, "teacher_portal")
    if role == "general":
        return library_has_feature(library, "member_portal")
    return False


def portal_capabilities_for_library(library: Optional[Library]) -> dict:
    """Summary dict of portal capabilities for templates and views."""
    unrestricted = not company_plans_configured()
    plan = get_active_plan(library)
    return {
        "plan":                 plan,
        "unrestricted_mode":    unrestricted,
        "is_institution":       is_institution_library(library),
        "is_public_library":    is_public_library(library),
        "student_portal":       library_has_feature(library, "student_portal"),
        "teacher_portal":       library_has_feature(library, "teacher_portal"),
        "member_portal":        library_has_feature(library, "member_portal"),
        "advance_booking":      library_has_feature(library, "advance_booking"),
    }
