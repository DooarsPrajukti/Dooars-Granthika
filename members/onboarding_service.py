"""
members/onboarding_service.py
─────────────────────────────
Unified onboarding & welcome-email dispatcher for every newly created or approved
Member, Student, and Teacher across:
  - Library Admin manual creation (`members.views.member_add`)
  - Library Admin bulk import (`members.views.member_import_bulk`)
  - Library Admin activation (`members.views.member_edit`)
  - REST API creation (`api.views.MemberViewSet.create`)
  - Public application approval (`members.application_views.member_application_action`)

Ensures every active Member / Student / Teacher receives:
  1. Provisioned portal login account (`username == member.member_id`, when eligible)
  2. Membership confirmation details & Login ID + Portal Sign-In URL
  3. Attached Foldable Landscape A5 Digital Library Card PDF
"""

from __future__ import annotations

import logging
from django.conf import settings
from django.urls import reverse

from core.email_service import is_deliverable_recipient, send_membership_card_email
from members.id_card import build_member_card_verify_url, build_member_digital_png
from portal.services import get_portal_login_path, provision_portal_account

logger = logging.getLogger(__name__)


def _resolve_library(member, library=None):
    if library is not None:
        return library
    try:
        return getattr(getattr(member, "owner", None), "library", None)
    except Exception:
        return None


def _resolve_portal_url(member, request=None) -> str:
    path = get_portal_login_path(getattr(member, "role", "general"))
    if request is not None:
        return request.build_absolute_uri(path)
    base_url = (getattr(settings, "SITE_URL", "") or "").strip().rstrip("/")
    return f"{base_url}{path}" if base_url else path


def build_member_card_package(member, *, library=None, request=None) -> tuple[bytes, str, str, str]:
    """Return ``(png_bytes, filename, verify_url, portal_url)`` for a member's Digital Card."""
    resolved_lib = _resolve_library(member, library)
    verify_url = build_member_card_verify_url(member, request=request)
    card_bytes, filename = build_member_digital_png(
        member,
        library=resolved_lib,
        verify_url=verify_url,
    )
    portal_url = _resolve_portal_url(member, request=request)
    return card_bytes, filename, verify_url, portal_url


def deliver_member_onboarding_email(
    member,
    *,
    library=None,
    request=None,
    application_number: str = "",
    synchronous: bool = True,
) -> dict:
    """
    Provision the portal login account (when eligible) and send ONE unified
    email containing Membership Confirmation, Login ID, OTP Sign-In details,
    and the attached Foldable Landscape A5 Digital Library Card PDF.

    Never raises; logs any delivery error clearly and returns a status dict.
    """
    resolved_lib = _resolve_library(member, library)
    portal_created = False
    portal_user = getattr(member, "user", None)

    if getattr(member, "status", "") == "active":
        try:
            was_missing = portal_user is None
            provisioned_user, _, _ = provision_portal_account(
                member,
                library=resolved_lib,
                send_email=False,
                request=request,
            )
            if provisioned_user is not None:
                portal_user = provisioned_user
                portal_created = was_missing
        except Exception:
            logger.exception(
                "Portal account provisioning failed during onboarding for member=%s",
                getattr(member, "pk", None),
            )

    login_id = (
        getattr(portal_user, "username", None)
        or getattr(member, "member_id", "")
        or ""
    ).strip()

    recipient = (getattr(member, "email", "") or "").strip()
    if not is_deliverable_recipient(recipient):
        msg = "Member does not have a deliverable email address."
        logger.warning(
            "Skipping onboarding email for member=%s (%s): %s",
            getattr(member, "pk", None),
            login_id,
            msg,
        )
        return {
            "ok": False,
            "email_sent": False,
            "portal_created": portal_created,
            "login_id": login_id,
            "error": msg,
        }

    try:
        pdf_bytes, filename, verify_url, portal_url = build_member_card_package(
            member,
            library=resolved_lib,
            request=request,
        )
        sent = bool(
            send_membership_card_email(
                member,
                resolved_lib,
                pdf_bytes,
                filename,
                verify_url,
                portal_url=portal_url,
                synchronous=synchronous,
                login_id=login_id,
                application_number=application_number,
            )
        )
        if not sent:
            msg = "Email backend did not accept the onboarding message."
            logger.error(
                "Onboarding card + login email rejected by backend for member=%s (%s) recipient=%s",
                getattr(member, "pk", None),
                login_id,
                recipient,
            )
            return {
                "ok": False,
                "email_sent": False,
                "portal_created": portal_created,
                "login_id": login_id,
                "error": msg,
            }

        logger.info(
            "Onboarding confirmation, Login ID & Digital Library Card PNG sent for member=%s (%s) to %s",
            getattr(member, "pk", None),
            login_id,
            recipient,
        )
        return {
            "ok": True,
            "email_sent": True,
            "portal_created": portal_created,
            "login_id": login_id,
            "error": "",
        }
    except Exception as exc:
        logger.exception(
            "Unexpected error delivering onboarding email for member=%s (%s)",
            getattr(member, "pk", None),
            login_id,
        )
        return {
            "ok": False,
            "email_sent": False,
            "portal_created": portal_created,
            "login_id": login_id,
            "error": str(exc),
        }
