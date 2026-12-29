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

    if not sub.is_active and not sub.is_non_expiring and sub.status in (
        Subscription.STATUS_ACTIVE,
        Subscription.STATUS_TRIAL,
        Subscription.STATUS_EXPIRED,
    ):
        sub.expire_to_free()
        sub.refresh_from_db()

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


FEATURE_ALIASES = {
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

_STUDENT_KEYS = {
    "student_portal", "student_dashboard", "student_profile", "student_book_catalog",
    "student_book_details", "student_borrowed_books", "student_book_requests",
    "student_prebooking", "student_renewals", "student_fines", "student_payment_history",
    "student_notifications",
}
_TEACHER_KEYS = {
    "teacher_portal", "teacher_dashboard", "teacher_profile", "teacher_book_catalog",
    "teacher_borrowing", "teacher_classrooms", "teacher_study_materials",
}
_MEMBER_KEYS = {
    "member_portal", "member_dashboard", "member_profile", "member_book_catalog",
    "member_borrowing_history", "member_book_requests", "member_prebooking",
    "member_renewals", "member_fines", "member_payment_history", "member_notifications",
}


def _is_role_eligible(library: Library, key: str) -> bool:
    if key in _STUDENT_KEYS and not is_institution_library(library):
        return False
    if key in _TEACHER_KEYS and not is_institution_library(library):
        return False
    if key in _MEMBER_KEYS and not is_public_library(library):
        return False
    return True


def evaluate_library_feature(
    library: Optional[Library],
    feature: str,
    _visited=None,
    _ignore_user_setting: bool = False,
) -> dict:
    """
    Evaluate a feature for *library* using the 4-level priority hierarchy:
      1. Global Company Restriction (Feature.is_active / Feature.is_globally_locked)
      2. Institution-Specific Company Override (LibraryFeatureOverride)
      3. Subscription Plan Entitlement (PlanEntitlement / CommonFeature)
      4. Institution Admin Feature Toggle (LibraryFeatureSetting)
    """
    base = {
        "key": feature,
        "allowed": False,
        "eligible": False,
        "locked_by_company": False,
        "enabled_by_company": False,
        "upgrade_required": False,
        "can_admin_toggle": False,
        "admin_enabled": False,
        "override_mode": "inherit",
        "status_code": "unavailable",
        "status_label": "Unavailable",
        "reason": "",
    }
    if library is None:
        return base

    visited = set(_visited or ())
    key = FEATURE_ALIASES.get(feature, feature)
    base["key"] = key
    if key in visited:
        return base
    visited.add(key)

    from subscriptions.models import (
        CommonFeature,
        Feature,
        LibraryFeatureOverride,
        LibraryFeatureSetting,
    )

    try:
        catalog_feature = Feature.objects.get(key=key)
    except Feature.DoesNotExist:
        return base

    if catalog_feature.implementation_status not in (Feature.STATUS_IMPLEMENTED, Feature.STATUS_PARTIAL):
        base["status_code"] = "unavailable"
        base["status_label"] = "Unavailable"
        return base

    # ── Priority 1: Global Company Restriction ───────────────────────────────
    if not catalog_feature.is_active:
        _save_feature_lock_state(library, catalog_feature, False, effective=False)
        return {
            **base,
            "locked_by_company": True,
            "status_code": "disabled_by_company",
            "status_label": "Disabled by Company",
            "reason": catalog_feature.global_lock_reason or "Globally disabled by platform administrator.",
        }

    if catalog_feature.is_globally_locked:
        _save_feature_lock_state(library, catalog_feature, False, effective=False)
        return {
            **base,
            "locked_by_company": True,
            "status_code": "locked_by_company",
            "status_label": "Locked by Company",
            "reason": catalog_feature.global_lock_reason or "Globally locked by platform administrator.",
        }

    # ── Role eligibility (Academic Institution vs Public Library) ─────────────
    role_eligible = _is_role_eligible(library, key)
    if not role_eligible:
        _save_feature_lock_state(library, catalog_feature, False, effective=False)
        return {
            **base,
            "status_code": "not_applicable",
            "status_label": "Not Applicable for Library Type",
        }

    # ── Priority 2: Institution-Specific Company Override ────────────────────
    override = (
        LibraryFeatureOverride.objects.filter(library=library, feature=catalog_feature)
        .only("mode", "reason")
        .first()
    )
    override_mode = override.mode if override else LibraryFeatureOverride.MODE_INHERIT
    override_reason = override.reason if override else ""

    if override_mode == LibraryFeatureOverride.MODE_LOCK:
        _save_feature_lock_state(library, catalog_feature, False, effective=False)
        return {
            **base,
            "override_mode": override_mode,
            "locked_by_company": True,
            "status_code": "locked_by_company",
            "status_label": "Locked by Company",
            "reason": override_reason or "Locked for this library by platform administrator.",
        }

    if override_mode == LibraryFeatureOverride.MODE_DISABLE:
        _save_feature_lock_state(library, catalog_feature, False, effective=False)
        return {
            **base,
            "override_mode": override_mode,
            "locked_by_company": True,
            "status_code": "disabled_by_company",
            "status_label": "Disabled by Company",
            "reason": override_reason or "Disabled for this library by platform administrator.",
        }

    override_granted = override_mode == LibraryFeatureOverride.MODE_GRANT

    # ── Priority 3: Subscription Plan Entitlement ────────────────────────────
    plans_exist = company_plans_configured()
    plan_enabled = False
    has_active_plan = True
    if override_granted:
        plan_enabled = True
    elif not plans_exist:
        plan_enabled = True
    else:
        plan = get_active_plan(library)
        if plan is None:
            has_active_plan = False
            plan_enabled = False
        else:
            common_enabled = CommonFeature.objects.filter(feature=catalog_feature, is_enabled=True).exists()
            if common_enabled:
                plan_enabled = True
            elif plan.feature_catalog_managed:
                entitlement = plan.feature_entitlements.filter(feature=catalog_feature).only("is_enabled").first()
                plan_enabled = bool(entitlement and entitlement.is_enabled)
            else:
                plan_enabled = (
                    bool(getattr(plan, catalog_feature.legacy_plan_field, False))
                    if catalog_feature.legacy_plan_field
                    else True
                )

    if not plan_enabled:
        _save_feature_lock_state(library, catalog_feature, False, effective=False)
        return {
            **base,
            "override_mode": override_mode,
            "upgrade_required": True,
            "status_code": "upgrade_required" if not has_active_plan else "not_in_plan",
            "status_label": "Upgrade Required" if not has_active_plan else "Not Included in Current Plan",
        }

    # Check upstream dependencies (Priority 1/2/3 level)
    for dependency in catalog_feature.dependencies.all():
        if dependency.key != key:
            dep_eval = evaluate_library_feature(library, dependency.key, visited, _ignore_user_setting=True)
            if not dep_eval["allowed"]:
                _save_feature_lock_state(library, catalog_feature, False, effective=False)
                return {
                    **base,
                    "override_mode": override_mode,
                    "locked_by_company": dep_eval["locked_by_company"],
                    "upgrade_required": dep_eval["upgrade_required"],
                    "status_code": dep_eval["status_code"],
                    "status_label": dep_eval["status_label"],
                    "reason": dep_eval["reason"],
                }

    can_toggle = catalog_feature.feature_type == Feature.TYPE_BOOLEAN
    if _ignore_user_setting:
        return {
            **base,
            "allowed": True,
            "eligible": True,
            "enabled_by_company": override_granted,
            "can_admin_toggle": can_toggle,
            "admin_enabled": True,
            "override_mode": override_mode,
            "status_code": "enabled_by_company" if override_granted else "available",
            "status_label": "Enabled by Company" if override_granted else "Available",
            "reason": override_reason,
        }

    # ── Priority 4: Institution Admin Feature Toggle ─────────────────────────
    setting = (
        LibraryFeatureSetting.objects.filter(library=library, feature=catalog_feature)
        .only("id", "is_enabled", "plan_eligible", "is_locked", "effective_enabled")
        .first()
    )
    admin_enabled = setting is None or setting.is_enabled
    effective = admin_enabled
    if effective:
        for dependency in catalog_feature.dependencies.all():
            if dependency.key != key:
                dep_full = evaluate_library_feature(library, dependency.key, visited, _ignore_user_setting=False)
                if not dep_full["allowed"]:
                    effective = False
                    break

    _save_feature_lock_state(library, catalog_feature, True, effective=effective, existing_setting=setting)
    return {
        **base,
        "allowed": bool(effective),
        "eligible": True,
        "enabled_by_company": override_granted,
        "can_admin_toggle": can_toggle,
        "admin_enabled": bool(admin_enabled),
        "override_mode": override_mode,
        "status_code": "enabled_by_company" if override_granted else "available",
        "status_label": "Enabled by Company" if override_granted else "Available",
        "reason": override_reason,
    }


def library_has_feature(library: Optional[Library], feature: str, _visited=None, _ignore_user_setting=False) -> bool:
    """
    Check feature access against Global Restriction, Institution Override,
    Active Subscription Plan, and Institution Admin Toggle. Fails closed.
    """
    return bool(
        evaluate_library_feature(
            library,
            feature,
            _visited=_visited,
            _ignore_user_setting=_ignore_user_setting,
        )["allowed"]
    )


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
    """Return the full feature registry with priority-resolved states for *library*."""
    if library is None:
        return []
    from subscriptions.models import Feature, LibraryFeatureSetting

    features = list(
        Feature.objects.exclude(key="staff_limit")
        .select_related("group")
        .prefetch_related("dependencies")
    )
    evaluations = {}
    for feature in features:
        evaluations[feature.pk] = evaluate_library_feature(library, feature.key)

    settings_by_feature = {
        setting.feature_id: setting
        for setting in LibraryFeatureSetting.objects.filter(library=library, feature__in=features)
    }
    results = []
    for feature in features:
        ev = evaluations[feature.pk]
        if ev["status_code"] == "not_applicable":
            continue
        setting = settings_by_feature.get(feature.pk)
        results.append({
            "feature": feature,
            "setting": setting,
            "eligible": bool(ev["eligible"]),
            "locked": not bool(ev["eligible"]),
            "enabled": bool(ev["admin_enabled"]),
            "effective_enabled": bool(ev["allowed"]),
            "status_code": ev["status_code"],
            "status_label": ev["status_label"],
            "upgrade_required": bool(ev["upgrade_required"]),
            "locked_by_company": bool(ev["locked_by_company"]),
            "enabled_by_company": bool(ev["enabled_by_company"]),
            "can_admin_toggle": bool(ev["can_admin_toggle"]),
            "override_mode": ev["override_mode"],
            "reason": ev["reason"],
        })
    return results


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
