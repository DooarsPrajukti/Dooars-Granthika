from __future__ import annotations

import logging

from django.db import transaction
from django.db.models.signals import post_save

logger = logging.getLogger(__name__)


def _check_clearance_after_save(sender, instance, **kwargs):
    member_id = getattr(instance, "member_id", None)
    if member_id is None and hasattr(instance, "transaction"):
        member_id = getattr(instance.transaction, "member_id", None)
    if member_id is None:
        return

    reason = "A new book, lost/damaged item, or unpaid fine was recorded."

    def check_after_commit(pk=member_id, cancellation_reason=reason):
        from .clearance import cancel_pending_clearances_for_member
        cancel_pending_clearances_for_member(pk, reason=cancellation_reason)

    transaction.on_commit(check_after_commit)


def connect_clearance_signals():
    from finance.models import Fine
    from transactions.models import MissingBook, Transaction as LibraryTransaction

    post_save.connect(
        _check_clearance_after_save,
        sender=LibraryTransaction,
        dispatch_uid="portal.clearance.transaction_saved",
        weak=False,
    )
    post_save.connect(
        _check_clearance_after_save,
        sender=Fine,
        dispatch_uid="portal.clearance.fine_saved",
        weak=False,
    )
    post_save.connect(
        _check_clearance_after_save,
        sender=MissingBook,
        dispatch_uid="portal.clearance.missing_book_saved",
        weak=False,
    )
