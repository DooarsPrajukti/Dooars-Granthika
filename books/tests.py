from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import close_old_connections
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.urls import reverse

from accounts.models import Library
from books.label_generator import calculate_label_layout
from books.models import Book, BookCopy, BookRegistrationBatch, Category, StockAudit, StockAuditItem
from books.services import create_book_copies
from members.models import Member
from transactions.models import Transaction

User = get_user_model()


class Module1BooksAndScanTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="bk_admin", password="secret")
        self.library = Library.objects.create(
            user=self.owner,
            library_name="Dooars Test Lib",
            institute_name="Dooars Inst",
            institute_type="Institution",
            institute_email="bk@example.com",
            address="Main Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.library.rules.is_setup_complete = True
        self.library.rules.save()
        self.cat = Category.objects.create(owner=self.owner, name="Engineering")
        self.book = Book.objects.create(
            owner=self.owner,
            isbn="9780131103627",
            title="The C Programming Language",
            author="Kernighan & Ritchie",
            category=self.cat,
            shelf_location="CS-1",
            total_copies=2,
            available_copies=2,
        )
        self.copies = create_book_copies(self.book, "DOO", 2)
        self.client.force_login(self.owner)

    def test_book_labels_and_catalogue_labels_pdf(self):
        resp = self.client.get(reverse("books:book_labels_pdf", args=[self.book.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertTrue(resp.content.startswith(b"%PDF"))

        single_resp = self.client.get(
            reverse("books:book_labels_pdf", args=[self.book.pk]),
            {"copy_id": self.copies[0].copy_id},
        )
        self.assertEqual(single_resp.status_code, 200)
        self.assertTrue(single_resp.content.startswith(b"%PDF"))

        cat_resp = self.client.get(reverse("books:catalogue_labels_pdf"))
        self.assertEqual(cat_resp.status_code, 200)
        self.assertTrue(cat_resp.content.startswith(b"%PDF"))

    def test_stock_audit_lifecycle_scan_complete_and_export(self):
        # Mark second copy as borrowed before starting audit
        c0, c1 = self.copies[0], self.copies[1]
        c1.borrow()

        resp = self.client.post(
            reverse("books:stock_audit_list"),
            {"title": "Annual 2026", "shelf_filter": "CS-1"},
        )
        audit = StockAudit.objects.get(owner=self.owner, title="Annual 2026")
        self.assertRedirects(resp, reverse("books:stock_audit_detail", args=[audit.pk]))
        self.assertEqual(audit.total_items, 2)
        # Borrowed copy is auto-marked borrowed_expected (verified=True)
        self.assertEqual(audit.verified_count, 1)

        # Scan c0 as present
        scan_resp = self.client.post(
            reverse("books:stock_audit_scan", args=[audit.pk]),
            data=f'{{"copy_id": "{c0.copy_id}", "finding": "present"}}',
            content_type="application/json",
        )
        self.assertEqual(scan_resp.status_code, 200)
        scan_data = scan_resp.json()
        self.assertTrue(scan_data["success"])
        self.assertEqual(scan_data["verified"], 2)
        self.assertEqual(scan_data["pending"], 0)

        # Complete audit
        comp_resp = self.client.post(reverse("books:stock_audit_complete", args=[audit.pk]))
        self.assertRedirects(comp_resp, reverse("books:stock_audit_detail", args=[audit.pk]))
        audit.refresh_from_db()
        self.assertEqual(audit.status, StockAudit.STATUS_COMPLETED)
        self.assertEqual(audit.missing_count, 0)

        # Export CSV
        csv_resp = self.client.get(reverse("books:stock_audit_export", args=[audit.pk]))
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn(c0.copy_id, csv_resp.content.decode("utf-8"))

    def test_transaction_scan_lookup_api(self):
        member = Member.objects.create(
            owner=self.owner,
            role="student",
            member_id="DGDOOST12260099",
            first_name="Riya",
            last_name="Das",
            email="riya@example.com",
            phone="9876543222",
            date_of_birth=date(2005, 5, 1),
            gender="F",
        )
        txn = Transaction.objects.create(
            library=self.library,
            member=member,
            book=self.book,
            book_copy=self.copies[0],
            issue_date=date.today(),
            due_date=date.today() + timedelta(days=14),
            status=Transaction.STATUS_ISSUED,
        )
        resp = self.client.get(
            reverse("transactions:scan_lookup_api"),
            {"code": self.copies[0].copy_id},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["found"])
        self.assertTrue(data["active_loan"])
        self.assertEqual(data["return_url"], reverse("transactions:return_book", args=[txn.pk]))


class PairedBookStickerLayoutTests(SimpleTestCase):
    def test_required_bulk_page_counts(self):
        for copy_count, expected_pages in ((1, 1), (10, 1), (11, 2), (20, 2), (105, 11)):
            with self.subTest(copy_count=copy_count):
                layout = calculate_label_layout(copy_count)
                self.assertEqual(layout["page_count"], expected_pages)
                self.assertEqual(layout["page_capacity"], 10)
                self.assertEqual(layout["copy_size_mm"], (27.0, 37.0))
                self.assertEqual(layout["book_size_mm"], (108.0, 37.0))

    def test_default_page_uses_ten_horizontal_sticker_pairs(self):
        layout = calculate_label_layout(10)
        self.assertEqual(layout["page_capacity"], 10)
        self.assertEqual((layout["columns"], layout["rows"]), (2, 5))

    def test_label_dimensions_are_fixed(self):
        layout = calculate_label_layout(11)
        self.assertEqual(layout["copy_size_mm"], (27.0, 37.0))
        self.assertEqual(layout["book_size_mm"], (108.0, 37.0))
        self.assertEqual(layout["page_count"], 2)


class PairedBookStickerViewTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="label_admin", password="secret")
        self.library = Library.objects.create(
            user=self.owner,
            library_name="Dooars Test Lib",
            institute_name="Dooars Inst",
            institute_type="Institution",
            institute_email="labels@example.com",
            address="Main Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.category = Category.objects.create(owner=self.owner, name="Engineering")
        self.book = Book.objects.create(
            owner=self.owner,
            isbn="9780131103696",
            title="Book for dual labels",
            author="A. Writer",
            category=self.category,
            shelf_location="ENG-1",
        )
        self.copy = create_book_copies(self.book, "LBL", 1)[0]
        self.client.force_login(self.owner)

    def test_one_copy_renders_paired_stickers_and_code128_from_copy_id(self):
        from books import label_generator

        with (
            patch("books.label_generator._draw_copy_sticker", wraps=label_generator._draw_copy_sticker) as copy_sticker,
            patch("books.label_generator._draw_book_sticker", wraps=label_generator._draw_book_sticker) as book_sticker,
            patch("books.label_generator.make_code128_png_bytes", wraps=label_generator.make_code128_png_bytes) as barcode,
        ):
            response = self.client.get(
                reverse("books:book_labels_pdf", args=[self.book.pk]),
                {"copy_id": self.copy.copy_id},
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertEqual(copy_sticker.call_count, 1)
        self.assertEqual(book_sticker.call_count, 1)
        self.assertEqual(barcode.call_args.args[0], self.copy.copy_id)
        self.assertEqual(barcode.call_args.kwargs, {
            "module_height": 11.5,
            "module_width": 0.60,
            "quiet_zone": 2.5,
        })

    def test_six_physical_books_render_six_of_each_sticker_type(self):
        from books import label_generator

        more_copies = create_book_copies(self.book, "LBL", 5)
        with (
            patch("books.label_generator._draw_copy_sticker", wraps=label_generator._draw_copy_sticker) as copy_sticker,
            patch("books.label_generator._draw_book_sticker", wraps=label_generator._draw_book_sticker) as book_sticker,
        ):
            label_generator.build_book_labels_pdf([self.copy, *more_copies])
        self.assertEqual(copy_sticker.call_count, 6)
        self.assertEqual(book_sticker.call_count, 6)

    def test_reprint_keeps_ids_and_copy_numbers(self):
        before = list(BookCopy.objects.filter(book=self.book).values_list("copy_id", "copy_number"))
        response = self.client.get(
            reverse("books:book_labels_pdf", args=[self.book.pk]),
            {"copy_id": self.copy.copy_id},
        )
        after = list(BookCopy.objects.filter(book=self.book).values_list("copy_id", "copy_number"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(after, before)

    def test_blank_author_does_not_break_label_pdf(self):
        book = Book.objects.create(
            owner=self.owner,
            isbn="9780131103697",
            title="Anonymous Book",
            author="",
            category=self.category,
        )
        copy = create_book_copies(book, "LBL", 1)[0]
        response = self.client.get(reverse("books:book_labels_pdf", args=[book.pk]), {"copy_id": copy.copy_id})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"%PDF"))

    def test_registration_batch_preview_is_owner_scoped_and_selectable(self):
        batch = BookRegistrationBatch.objects.create(owner=self.owner, source="import")
        create_book_copies(self.book, "LBL", 1, registration_batch=batch)
        other_book = Book.objects.create(
            owner=self.owner,
            isbn="9780131103698",
            title="Another Batch Title",
            author="B. Writer",
            category=self.category,
        )
        create_book_copies(other_book, "LBL", 1, registration_batch=batch)

        response = self.client.get(
            reverse("books:catalogue_labels_preview"),
            {"batch_id": str(batch.batch_id)},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["copy_count"], 2)
        self.assertEqual(response.context["page_count"], 1)
        self.assertEqual(response.context["selected_batch_id"], str(batch.batch_id))
        catalogue_response = self.client.get(reverse("books:book_list"))
        self.assertContains(catalogue_response, str(batch.batch_id))

    def test_registration_batch_from_another_owner_is_not_exposed(self):
        other_owner = User.objects.create_user(username="other_label_admin", password="secret")
        other_batch = BookRegistrationBatch.objects.create(owner=other_owner, source="import")
        response = self.client.get(
            reverse("books:catalogue_labels_preview"),
            {"batch_id": str(other_batch.batch_id)},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["copy_count"], 0)

    def test_selected_books_keep_fixed_dimensions_in_preview(self):
        second_book = Book.objects.create(
            owner=self.owner,
            isbn="9780131103699",
            title="Second Selection Title",
            author="C. Writer",
            category=self.category,
        )
        second_copy = create_book_copies(second_book, "LBL", 1)[0]
        preview_url = (
            f"{reverse('books:catalogue_labels_preview')}?"
            f"book_id={self.book.pk}&book_id={second_book.pk}"
        )
        response = self.client.get(preview_url, {
            "main_width": "80",
            "main_height": "45",
            "spine_width": "16",
            "spine_height": "70",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["copy_count"], 2)
        self.assertEqual(response.context["copy_width"], 27.0)
        self.assertEqual(response.context["copy_height"], 37.0)
        self.assertEqual(response.context["book_width"], 108.0)
        self.assertEqual(response.context["book_height"], 37.0)
        self.assertEqual(response.context["page_capacity"], 10)
        self.assertNotContains(response, 'name="main_width"')
        self.assertNotContains(response, 'name="spine_height"')
        self.assertEqual(second_copy.copy_number, 1)

    def test_eleven_copies_paginate_ten_per_page(self):
        from books import label_generator

        extra = create_book_copies(self.book, "LBL", 10)  # + self.copy = 11 copies
        all_copies = [self.copy, *extra]
        with patch("reportlab.pdfgen.canvas.Canvas.showPage", autospec=True) as mock_show:
            pdf_bytes, filename = label_generator.build_book_labels_pdf(all_copies)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))
        self.assertTrue(filename.endswith("_paired_stickers.pdf"))
        self.assertEqual(mock_show.call_count, 2)  # 1 page break after 10 + 1 final page

    def test_long_title_is_truncated_inside_label_without_failing_pdf(self):
        book = Book.objects.create(
            owner=self.owner,
            isbn="9780131103689",
            title="A very long title " * 13,
            author="A. Writer",
            category=self.category,
        )
        copy = create_book_copies(book, "LBL", 1)[0]
        response = self.client.get(
            reverse("books:book_labels_pdf", args=[book.pk]),
            {"copy_id": copy.copy_id},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"%PDF"))


class BibliographicCopyNumberTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="copy_number_admin", password="secret")
        self.category = Category.objects.create(owner=self.owner, name="History")
        self.book = Book.objects.create(
            owner=self.owner,
            isbn="9780131103700",
            title="Shared Edition Title",
            author="Same Author",
            category=self.category,
            edition="First",
        )

    def test_editions_continue_same_sequence_but_other_titles_and_authors_start_fresh(self):
        copies = create_book_copies(self.book, "SEQ", 2)
        second_edition = Book.objects.create(
            owner=self.owner,
            isbn="9780131103701",
            title=self.book.title,
            author=self.book.author,
            category=self.category,
            edition="Second",
        )
        edition_copy = create_book_copies(second_edition, "SEQ", 1)[0]
        other_author = Book.objects.create(
            owner=self.owner,
            isbn="9780131103702",
            title=self.book.title,
            author="Different Author",
            category=self.category,
        )
        other_title = Book.objects.create(
            owner=self.owner,
            isbn="9780131103703",
            title="Different Title",
            author=self.book.author,
            category=self.category,
        )

        self.assertEqual([copy.copy_number for copy in copies], [1, 2])
        self.assertEqual(edition_copy.copy_number, 3)
        self.assertEqual(create_book_copies(other_author, "SEQ", 1)[0].copy_number, 1)
        self.assertEqual(create_book_copies(other_title, "SEQ", 1)[0].copy_number, 1)

    def test_deleted_copy_number_is_not_reused(self):
        copies = create_book_copies(self.book, "SEQ", 2)
        copies[1].delete()
        replacement = create_book_copies(self.book, "SEQ", 1)[0]
        self.assertEqual(replacement.copy_number, 3)

    def test_deleting_book_does_not_reset_sequence(self):
        create_book_copies(self.book, "SEQ", 2)
        self.book.delete()
        replacement_book = Book.objects.create(
            owner=self.owner,
            isbn="9780131103704",
            title="Shared Edition Title",
            author="Same Author",
            category=self.category,
            edition="Replacement record",
        )
        replacement = create_book_copies(replacement_book, "SEQ", 1)[0]
        self.assertEqual(replacement.copy_number, 3)


class ConcurrentCopyNumberTests(TransactionTestCase):
    reset_sequences = True

    def test_simultaneous_registrations_receive_distinct_copy_numbers(self):
        owner = User.objects.create_user(username="concurrent_label_admin", password="secret")
        category = Category.objects.create(owner=owner, name="Science")
        book = Book.objects.create(
            owner=owner,
            isbn="9780131103710",
            title="Concurrent Title",
            author="Concurrent Author",
            category=category,
        )
        gate = Barrier(2)

        def register_one_copy():
            close_old_connections()
            try:
                current_book = Book.objects.get(pk=book.pk)
                gate.wait(timeout=10)
                return create_book_copies(current_book, "CON", 1)[0].copy_number
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            numbers = list(pool.map(lambda _index: register_one_copy(), range(2)))
        self.assertEqual(sorted(numbers), [1, 2])
