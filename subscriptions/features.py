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

from datetime import date
from typing import Optional

from accounts.models import Library


PUBLIC_LIBRARY_TYPES = ("government_rural", "government_urban")


def is_institution_library(library: Optional[Library]) -> bool:
    return bool(library and library.institute_type == "Institution")


def is_public_library(library: Optional[Library]) -> bool:
    return bool(library and library.institute_type in PUBLIC_LIBRARY_TYPES)


def get_active_plan(library: Optional[Library]):
    """
    Return the active `subscriptions.Plan` for *library*, or None if expired/missing.
    Falls back gracefully between `subscriptions.Subscription` and `accounts.Subscription`.
    """
    if library is None:
        return None

    from subscriptions.models import Plan, Subscription

    sub = None
    try:
        sub = library.subscription_detail
    except Subscription.DoesNotExist:
        sub = None
    except Exception:
        sub = None

    if sub is not None:
        if sub.is_active:
            return sub.plan
        return None

    # Fallback: legacy accounts.Subscription row synced via superuser actions
    try:
        acc_sub = library.subscription
        if acc_sub and acc_sub.is_active and acc_sub.expiry_date >= date.today():
            return Plan.objects.filter(slug=acc_sub.plan).first()
    except Exception:
        pass
    return None


def library_has_feature(library: Optional[Library], feature: str) -> bool:
    """
    Check if *library* has an active plan that enables *feature*, enforcing
    Institution vs Rural/Urban library rules.
    """
    plan = get_active_plan(library)
    if plan is None:
        return False

    if feature == "student_portal":
        return is_institution_library(library) and bool(plan.allow_student_portal)
    if feature == "teacher_portal":
        return is_institution_library(library) and bool(plan.allow_teacher_portal)
    if feature == "member_portal":
        return is_public_library(library) and bool(plan.allow_member_portal)
    if feature in ("advance_booking", "prebooking"):
        return bool(plan.allow_advance_booking)

    feature_map = {
        "reports":          "allow_reports",
        "export":           "allow_export",
        "sms":              "allow_sms",
        "email_reminders":  "allow_email_reminders",
        "api_access":       "allow_api_access",
        "custom_branding":  "allow_custom_branding",
        "priority_support": "priority_support",
    }
    attr = feature_map.get(feature)
    if attr:
        return bool(getattr(plan, attr, False))
    return False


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
    plan = get_active_plan(library)
    return {
        "plan":                 plan,
        "is_institution":       is_institution_library(library),
        "is_public_library":    is_public_library(library),
        "student_portal":       library_has_feature(library, "student_portal"),
        "teacher_portal":       library_has_feature(library, "teacher_portal"),
        "member_portal":        library_has_feature(library, "member_portal"),
        "advance_booking":      library_has_feature(library, "advance_booking"),
    }
