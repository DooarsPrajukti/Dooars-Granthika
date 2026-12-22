"""
core/gdrive_signals.py
──────────────────────
Lightweight post_save signal hooks that schedule Google Drive auto-sync
after transaction commit for Library Admins and Portal Members who have
connected Google Drive with auto_sync_enabled=True.
"""

from __future__ import annotations

from django.db import transaction as db_tx
from django.db.models.signals import post_save


def _schedule_for_user(user) -> None:
    if not user or not getattr(user, "pk", None):
        return
    from core.gdrive_backup import trigger_auto_drive_backup

    db_tx.on_commit(lambda u=user: trigger_auto_drive_backup(u))


def _on_member_saved(sender, instance, **kwargs):
    _schedule_for_user(getattr(instance, "owner", None))
    _schedule_for_user(getattr(instance, "user", None))


def _on_transaction_saved(sender, instance, **kwargs):
    lib = getattr(instance, "library", None)
    _schedule_for_user(getattr(lib, "user", None))
    member = getattr(instance, "member", None)
    _schedule_for_user(getattr(member, "user", None))


def _on_payment_saved(sender, instance, **kwargs):
    lib = getattr(instance, "library", None)
    _schedule_for_user(getattr(lib, "user", None))
    try:
        member = instance.fine.transaction.member
        _schedule_for_user(getattr(member, "user", None))
    except Exception:
        pass


def _on_expense_or_purchase_saved(sender, instance, **kwargs):
    lib = getattr(instance, "library", None)
    _schedule_for_user(getattr(lib, "user", None))


def connect_gdrive_backup_signals() -> None:
    from django.apps import apps

    for label, receiver in (
        ("members.Member", _on_member_saved),
        ("transactions.Transaction", _on_transaction_saved),
        ("finance.Payment", _on_payment_saved),
        ("finance.Expense", _on_expense_or_purchase_saved),
        ("finance.BookPurchase", _on_expense_or_purchase_saved),
    ):
        try:
            model = apps.get_model(label)
            post_save.connect(receiver, sender=model, dispatch_uid=f"gdrive_auto_{label}")
        except LookupError:
            continue
