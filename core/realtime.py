import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction

logger = logging.getLogger(__name__)


ALLOWED_RESOURCES = {
    "dashboard", "books", "members", "registrations", "prebookings",
    "transactions", "finance", "reports", "notifications",
    "portal", "settings", "subscriptions", "acquisitions",
    "classrooms", "study_materials", "profile", "library",
}

ALLOWED_ACTIONS = {
    "created", "updated", "deleted", "status_changed", "changed",
}


def publish_live_update(
    library_id,
    resource,
    action="changed",
    member_id=None,
    member_ids=None,
    broadcast_portal=False,
):
    """Publish minimal events after the current database transaction commits."""

    try:
        library_id = int(library_id)
    except (TypeError, ValueError):
        return False

    if library_id <= 0 or resource not in ALLOWED_RESOURCES:
        return False

    if action not in ALLOWED_ACTIONS:
        return False

    raw_ids = []

    if member_id is not None:
        raw_ids.append(member_id)

    if member_ids is not None:
        if not isinstance(member_ids, (list, tuple, set)):
            return False
        raw_ids.extend(member_ids)

    normalized_ids = set()

    for value in raw_ids:
        try:
            value = int(value)
        except (TypeError, ValueError):
            return False

        if value <= 0:
            return False

        normalized_ids.add(value)

    event = {
        "type": "live.update",
        "resource": resource,
        "action": action,
    }

    conn = transaction.get_connection()
    dedupe_key = (
        library_id,
        resource,
        action,
        tuple(sorted(normalized_ids)),
        bool(broadcast_portal),
    )
    if conn.in_atomic_block:
        for entry in conn.run_on_commit:
            fn = entry[1] if len(entry) >= 2 else None
            if getattr(fn, "_dg_key", None) == dedupe_key:
                return True

    def dispatch():
        layer = get_channel_layer()

        if layer is None:
            logger.warning("Live sync channel layer is unavailable.")
            return

        # One event for all connected administrators of this library.
        groups = ["dg_library_" + str(library_id)]

        # Shared library-wide catalog/settings events also notify connected portal users.
        if broadcast_portal:
            groups.append("dg_library_portal_" + str(library_id))

        # Individual members receive only their own targeted event.
        groups.extend(
            "dg_member_" + str(pk)
            for pk in sorted(normalized_ids)
        )

        for group_name in groups:
            try:
                async_to_sync(layer.group_send)(group_name, event)
            except Exception:
                logger.exception(
                    "Live update dispatch failed for group %s",
                    group_name,
                )

    dispatch._dg_key = dedupe_key
    transaction.on_commit(dispatch)
    return True
