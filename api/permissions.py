"""
api/permissions.py
──────────────────
Role-based multi-tenant DRF permission classes for Dooars Granthika.
"""

from rest_framework.permissions import BasePermission


class IsLibraryAdmin(BasePermission):
    """Allow only authenticated Library Admins (blocks portal members & unowned accounts)."""

    message = "Library administrator account required."

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if hasattr(user, "member_profile"):
            return False
        return hasattr(user, "library")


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
        return role_has_portal_access(library, member.role)


class IsLibraryAdminOrPortalMember(BasePermission):
    """Allow either a Library Admin or an active Portal Member (blocks superuser/staff)."""

    message = "Library Admin or active Portal Member account required."

    def has_permission(self, request, view):
        return (
            IsLibraryAdmin().has_permission(request, view)
            or IsPortalMember().has_permission(request, view)
        )
