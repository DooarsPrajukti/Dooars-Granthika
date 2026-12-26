from __future__ import annotations

import logging

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)


def cancel_pending_clearances_for_member(member_id: int, *, reason: str) -> int:
    """Cancel pending requests after a blocking obligation is committed."""
    from members.models import Member
    from members.views import _build_blocking_reasons
    from portal.models import ClearanceRequest, ClearanceRequestAudit, PortalNotification
    from portal.services import create_portal_notification

    try:
        member = Member.objects.select_related("owner").get(pk=member_id)
        library = getattr(member.owner, "library", None)
        if library is None:
            return 0

        with transaction.atomic():
            member = Member.objects.select_for_update().select_related("owner").get(pk=member_id)
            blocking = _build_blocking_reasons(member, member.owner)
            if not blocking["has_blocking"]:
                return 0

            pending = list(
                ClearanceRequest.objects.select_for_update().filter(
                    library=library,
                    member=member,
                    status=ClearanceRequest.STATUS_PENDING,
                )
            )
            revoked = member.clearance_status == "cleared"
            now = timezone.now()
            if revoked:
                member.clearance_status = "pending"
                member.clearance_date = None
                member.cleared_by = None
                member.save(update_fields=["clearance_status", "clearance_date", "cleared_by"])
                previous_clearance = ClearanceRequest.objects.filter(
                    library=library,
                    member=member,
                    status=ClearanceRequest.STATUS_APPROVED,
                ).order_by("-resolved_at", "-pk").first()
                if previous_clearance:
                    ClearanceRequestAudit.objects.create(
                        clearance_request=previous_clearance,
                        from_status=ClearanceRequest.STATUS_APPROVED,
                        to_status="revoked",
                        reason=reason[:500],
                    )
            for clearance_request in pending:
                clearance_request.status = ClearanceRequest.STATUS_CANCELLED
                clearance_request.cancelled_at = now
                clearance_request.resolved_at = now
                clearance_request.cancellation_reason = reason[:500]
                clearance_request.save(update_fields=["status", "cancelled_at", "resolved_at", "cancellation_reason"])
                ClearanceRequestAudit.objects.create(
                    clearance_request=clearance_request,
                    from_status=ClearanceRequest.STATUS_PENDING,
                    to_status=ClearanceRequest.STATUS_CANCELLED,
                    reason=reason[:500],
                )

        if pending or revoked:
            create_portal_notification(
                library=library,
                member=member,
                title="Clearance Status Updated",
                message=(
                    f"Your previous clearance is no longer valid because a new blocking issue was recorded: {reason}"
                    if revoked
                    else f"Your pending clearance request was cancelled because a new blocking issue was recorded: {reason}"
                ),
                notif_type=PortalNotification.TYPE_GENERAL,
                link_url="/portal/clearance/",
            )
            from dashboards.models import LibraryNotification
            from dashboards.services import create_library_notification

            create_library_notification(
                library=library,
                member=member,
                title=f"Clearance Automatically Cancelled: {member.full_name}",
                message=(
                    f"A previously approved clearance was revoked after a new blocking issue: {reason}"
                    if revoked
                    else f"A pending clearance request was cancelled after a new blocking issue: {reason}"
                ),
                notif_type=LibraryNotification.TYPE_CLEARANCE_REQUEST,
                link_url="/members/clearance/pending/",
            )
            try:
                from core.email_service import send_clearance_auto_cancelled_email
                if pending:
                    send_clearance_auto_cancelled_email(member, reason)
            except Exception:
                logger.exception("Could not queue clearance cancellation email for member %s", member.pk)
        return len(pending) + int(revoked)
    except Exception:
        logger.exception("Automatic clearance cancellation failed for member %s", member_id)
        return 0
