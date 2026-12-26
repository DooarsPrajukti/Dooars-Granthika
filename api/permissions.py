"""
api/permissions.py
──────────────────
Role-based multi-tenant DRF permission classes for Dooars Granthika.
"""

from rest_framework.permissions import BasePermission


def _resolve_library_for_api_user(user):
    if not user or not user.is_authenticated:
        return None
    if hasattr(user, "library"):
        return user.library
    member = getattr(user, "member_profile", None)
    if member is not None:
        try:
            return member.owner.library
        except Exception:
            return None
    return None


def _check_api_route_entitlements(perm_obj, request) -> bool:
    """Enforce subscription/company feature permissions after DRF auth runs (covers JWT too)."""
    match = getattr(request, "resolver_match", None)
    route_name = getattr(match, "view_name", "") if match else ""
    if not route_name:
        return True
    from subscriptions.middleware import get_required_features_for_route
    required = get_required_features_for_route(route_name, request)
    if not required:
        return True
    library = _resolve_library_for_api_user(request.user)
    if library is None:
        return False
    from subscriptions.views import _resolve_subscription
    _resolve_subscription(library)
    from subscriptions.features import evaluate_library_feature, library_has_feature
    for feature_key in required:
        if not library_has_feature(library, feature_key):
            ev = evaluate_library_feature(library, feature_key)
            if ev["status_code"] == "disabled_by_company":
                perm_obj.message = f"Feature '{feature_key}' has been disabled by the platform administrator."
            elif ev["locked_by_company"]:
                perm_obj.message = f"Feature '{feature_key}' is locked for this library by the platform administrator."
            else:
                perm_obj.message = f"Feature '{feature_key}' is not included in the library's active subscription plan."
            return False
    return True


class IsLibraryAdmin(BasePermission):
    """Allow only authenticated Library Admins (blocks portal members & unowned accounts)."""

    message = "Library administrator account required."

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if hasattr(user, "member_profile") or not hasattr(user, "library"):
            return False
        return _check_api_route_entitlements(self, request)


class IsPortalMember(BasePermission):
    """Allow only active Portal Members whose Library plan enables their portal role."""

    message = "Active portal member account with portal plan access required."

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        member = getattr(user, "member_profile", None)
        if member is None or member.status != "active":
            return False
        try:
            library = member.owner.library
        except Exception:
            return False
        from subscriptions.features import role_has_portal_access
        if not role_has_portal_access(library, member.role):
            return False
        return _check_api_route_entitlements(self, request)


class IsLibraryAdminOrPortalMember(BasePermission):
    """Allow either a Library Admin or an active Portal Member (blocks superuser/staff)."""

    message = "Library Admin or active Portal Member account required."

    def has_permission(self, request, view):
        admin_perm = IsLibraryAdmin()
        if admin_perm.has_permission(request, view):
            return True
        portal_perm = IsPortalMember()
        if portal_perm.has_permission(request, view):
            return True
        self.message = (
            admin_perm.message
            if getattr(request.user, "library", None) is not None
            else portal_perm.message
        )
        return False
