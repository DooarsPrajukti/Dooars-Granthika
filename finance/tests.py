import re
from datetime import datetime, timezone
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from accounts.models import Library
from .models import Payment
from .receipt_pdf import build_payment_receipt_pdf


class PaymentReceiptPdfTests(SimpleTestCase):
    def test_receipt_pdf_is_valid_and_remains_one_page_with_long_breakdown(self):
        payment = SimpleNamespace(
            pk=42,
            amount="12345.60",
            receipt_number="RCT-DG-DOO-12345678",
            gateway_payment_id="",
            transaction_date=datetime(2026, 12, 23, 10, 30, tzinfo=timezone.utc),
            status="success",
            method="cash",
            member_name="Anita Das",
            member_id_snapshot="DGDOOST12260001",
            book_title="A book title that may be long enough to wrap neatly in the receipt layout",
            transaction_id_snapshot="DGDOOTR123456",
            fine_id_snapshot="DGDOOFN123456",
            collected_by="Library Admin",
            get_status_display=lambda: "Success",
            get_method_display=lambda: "Cash",
        )
        library = SimpleNamespace(library_name="Dooars Granthika Library", library_logo=None)
        fines = [
            SimpleNamespace(
                fine_type="late",
                amount="25.00",
                book_title=f"Long fine breakdown title {index} " + ("Research reference " * 7),
                transaction=None,
                get_fine_type_display=lambda: "Late return fine",
            )
            for index in range(18)
        ]

        pdf_bytes = build_payment_receipt_pdf(payment=payment, library=library, fines=fines)

        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertEqual(len(re.findall(rb"/Type\s*/Page\b", pdf_bytes)), 1)


class PaymentReceiptDownloadViewTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.admin = user_model.objects.create_user("receipt_admin", password="test-pass")
        self.other_admin = user_model.objects.create_user("other_receipt_admin", password="test-pass")
        self.library = Library.objects.create(
            user=self.admin,
            library_name="Dooars College Library",
            institute_name="Dooars College",
            institute_type="Institution",
            institute_email="receipt-library@example.test",
            address="Main Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        Library.objects.create(
            user=self.other_admin,
            library_name="Other Library",
            institute_name="Other Institute",
            institute_type="Institution",
            institute_email="other-receipt@example.test",
            address="Other Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.payment = Payment.objects.create(
            library=self.library,
            amount="125.50",
            method=Payment.METHOD_CASH,
            status=Payment.STATUS_SUCCESS,
            receipt_number="RCT-DG-DOO-87654321",
            member_name="Rina Das",
            member_id_snapshot="DGDOOST12260002",
            book_title="Library book",
        )

    def test_download_returns_pdf_and_is_library_scoped(self):
        self.client.force_login(self.admin)
        response = self.client.get(
            reverse("finance:payment_receipt", args=[self.payment.pk]),
            {"download": "1"},
            secure=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("attachment;", response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"%PDF-"))

        self.client.force_login(self.other_admin)
        isolated = self.client.get(
            reverse("finance:payment_receipt", args=[self.payment.pk]),
            {"download": "1"},
            secure=True,
        )
        self.assertEqual(isolated.status_code, 404)
