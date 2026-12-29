from __future__ import annotations

from django.db.models.signals import post_save


def _on_book_saved(sender, instance, **kwargs):
    from portal.services import fulfill_acquisition_requests_for_book
    fulfill_acquisition_requests_for_book(instance)


def _on_book_copy_saved(sender, instance, created, **kwargs):
    if not created or not getattr(instance, "book_id", None):
        return
    from portal.services import fulfill_acquisition_requests_for_book
    fulfill_acquisition_requests_for_book(instance.book)


def connect_book_signals():
    from books.models import Book, BookCopy

    post_save.connect(
        _on_book_saved,
        sender=Book,
        dispatch_uid="books.acquisition.book_saved",
        weak=False,
    )
    post_save.connect(
        _on_book_copy_saved,
        sender=BookCopy,
        dispatch_uid="books.acquisition.book_copy_saved",
        weak=False,
    )
