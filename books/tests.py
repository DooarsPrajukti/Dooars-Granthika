from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.models import Library
from books.models import Book, BookCopy, Category, StockAudit, StockAuditItem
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
