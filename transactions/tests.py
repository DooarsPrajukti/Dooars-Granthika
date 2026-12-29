from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Library
from books.models import Book, BookCopy
from finance.models import Fine
from members.models import Member
from portal.models import PortalNotification
from portal.services import provision_portal_account
from subscriptions.models import (
    Feature,
    Plan,
    PlanEntitlement,
    Subscription,
)
from transactions.fine_sync import sync_fine_interest_for_library
from transactions.models import Transaction


class IssueLookupApiTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.admin = user_model.objects.create_user("scan_admin", password="test-pass")
        self.other_admin = user_model.objects.create_user("other_scan_admin", password="test-pass")
        self.library = Library.objects.create(
            user=self.admin,
            library_name="Dooars College Library",
            institute_name="Dooars College",
            institute_type="Institution",
            institute_email="library@example.test",
            address="Main Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.library.rules.is_setup_complete = True
        self.library.rules.save()
        self.other_library = Library.objects.create(
            user=self.other_admin,
            library_name="Other Library",
            institute_name="Other Institute",
            institute_type="Institution",
            institute_email="other@example.test",
            address="Other Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.other_library.rules.is_setup_complete = True
        self.other_library.rules.save()
        self.member = Member.objects.create(
            owner=self.admin,
            role="student",
            member_id="DGDOOST12260001",
            first_name="Anita",
            last_name="Das",
            email="anita@example.test",
            phone="9876543210",
            date_of_birth=date(2005, 1, 2),
            gender="F",
            clearance_status="cleared",
        )
        self.book = Book.objects.create(
            owner=self.admin,
            isbn="9780132350884",
            title="Clean Code",
            author="Robert C. Martin",
            shelf_location="A-2",
        )
        self.copy = BookCopy.objects.create(
            book=self.book,
            copy_id="DGDGRBK1226001",
            copy_number=1,
        )
        self.client.force_login(self.admin)

    def test_member_lookup_returns_member_and_borrowing_summary(self):
        response = self.client.get(
            reverse("transactions:member_lookup_api"),
            {"member_id": self.member.member_id.lower()},
            secure=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["found"])
        self.assertEqual(response.json()["member_id"], self.member.member_id)
        self.assertEqual(response.json()["status"], "active")
        self.assertEqual(response.json()["active_loans"], 0)

        self.client.force_login(self.other_admin)
        isolated = self.client.get(
            reverse("transactions:member_lookup_api"),
            {"member_id": self.member.member_id},
            secure=True,
        )
        self.assertEqual(isolated.status_code, 200)
        self.assertFalse(isolated.json()["found"])

    def test_book_lookup_returns_copy_metadata_and_rejects_another_tenant(self):
        response = self.client.get(
            reverse("transactions:book_lookup_api"),
            {"book_id": self.copy.copy_id},
            secure=True,
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["found"])
        self.assertEqual(payload["book_id"], self.copy.copy_id)
        self.assertEqual(payload["shelf_location"], "A-2")
        self.assertEqual(payload["copy_status"], BookCopy.Status.AVAILABLE)

        whitespace_scan = self.client.get(
            reverse("transactions:book_lookup_api"),
            {"book_id": f" {self.copy.copy_id[:7]}\n{self.copy.copy_id[7:].lower()} "},
            secure=True,
        )
        self.assertEqual(whitespace_scan.status_code, 200)
        self.assertTrue(whitespace_scan.json()["found"])

        self.client.force_login(self.other_admin)
        isolated = self.client.get(
            reverse("transactions:book_lookup_api"),
            {"book_id": self.copy.copy_id},
            secure=True,
        )
        self.assertEqual(isolated.status_code, 200)
        self.assertFalse(isolated.json()["found"])


@override_settings(
    SECURE_SSL_REDIRECT=False,
    RAZORPAY_KEY_ID="rzp_test_unit_key",
    RAZORPAY_KEY_SECRET="rzp_test_unit_secret",
)
class ReturnSettlementAndFineInterestTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.admin = user_model.objects.create_user("fine_admin", password="test-pass")
        self.library = Library.objects.create(
            user=self.admin,
            library_name="Alipurduar Test Library",
            institute_name="Alipurduar College",
            institute_type="Institution",
            institute_email="apd@example.test",
            address="Station Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        rules = self.library.rules
        rules.is_setup_complete = True
        rules.auto_fine = True
        rules.late_fine = Decimal("10.00")
        rules.grace_period = 0
        rules.enable_fine_interest = True
        rules.fine_due_days = 7
        rules.fine_interest_rate = Decimal("10.00")
        rules.fine_interest_basis = "monthly"
        rules.save()

        self.member = Member.objects.create(
            owner=self.admin,
            role="student",
            member_id="DGAPDST12260001",
            first_name="Riya",
            last_name="Sen",
            email="riya@example.test",
            phone="9876543211",
            date_of_birth=date(2004, 5, 10),
            gender="F",
            clearance_status="cleared",
        )
        self.member_user, _, _ = provision_portal_account(
            self.member,
            library=self.library,
            send_email=False,
        )

        self.book = Book.objects.create(
            owner=self.admin,
            isbn="9780134685991",
            title="Effective Java",
            author="Joshua Bloch",
            shelf_location="B-1",
            price=Decimal("500.00"),
        )
        self.copy = BookCopy.objects.create(
            book=self.book,
            copy_id="DGAPDBK1226001",
            copy_number=1,
            status=BookCopy.Status.BORROWED,
        )
        self.client.force_login(self.admin)

    def _create_overdue_loan(self, days_overdue: int = 5) -> Transaction:
        today = date.today()
        return Transaction.objects.create(
            library=self.library,
            member=self.member,
            book=self.book,
            book_copy=self.copy,
            issue_date=today - timedelta(days=14 + days_overdue),
            due_date=today - timedelta(days=days_overdue),
            status=Transaction.STATUS_OVERDUE,
            fine_rate_per_day=Decimal("10.00"),
        )

    def test_return_book_pay_now_redirects_to_process_payment(self):
        txn = self._create_overdue_loan(days_overdue=4)
        response = self.client.post(
            reverse("transactions:return_book", args=[txn.pk]),
            {
                "return_date": date.today().isoformat(),
                "condition": "good",
                "damage_charge": "0.00",
                "settlement_mode": "pay_now",
            },
        )
        fine = Fine.objects.get(library=self.library, transaction=txn, fine_type=Fine.TYPE_OVERDUE)
        self.assertEqual(fine.status, Fine.STATUS_UNPAID)
        self.assertEqual(fine.principal_amount, Decimal("40.00"))
        self.assertEqual(fine.amount, Decimal("40.00"))
        self.assertEqual(fine.payment_due_date, date.today() + timedelta(days=7))
        self.assertRedirects(
            response,
            reverse("finance:process_payment") + f"?fine_id={fine.fine_id}",
            fetch_redirect_response=False,
        )

    def test_return_book_pay_later_even_when_damaged_stays_unpaid_and_notifies_portal(self):
        txn = self._create_overdue_loan(days_overdue=3)
        response = self.client.post(
            reverse("transactions:return_book", args=[txn.pk]),
            {
                "return_date": date.today().isoformat(),
                "condition": "damaged",
                "damage_charge": "250.00",
                "settlement_mode": "pay_later",
            },
        )
        self.assertRedirects(
            response,
            reverse("transactions:transaction_detail", args=[txn.pk]),
            fetch_redirect_response=False,
        )
        dmg_fine = Fine.objects.get(library=self.library, transaction=txn, fine_type=Fine.TYPE_DAMAGE)
        self.assertEqual(dmg_fine.status, Fine.STATUS_UNPAID)
        self.assertEqual(dmg_fine.principal_amount, Decimal("250.00"))
        self.assertEqual(dmg_fine.amount, Decimal("250.00"))
        self.assertEqual(dmg_fine.payment_due_date, date.today() + timedelta(days=7))

        notif = PortalNotification.objects.filter(
            library=self.library, member=self.member
        ).order_by("-created_at").first()
        self.assertIsNotNone(notif)
        self.assertEqual(notif.link_url, reverse("portal:my_fines"))
        self.assertIn("Pay Now via Razorpay", notif.message)

    def test_fine_interest_accrues_after_due_date_and_respects_toggle(self):
        txn = self._create_overdue_loan(days_overdue=2)
        today = date.today()
        fine = Fine.objects.create(
            library=self.library,
            transaction=txn,
            fine_type=Fine.TYPE_OVERDUE,
            principal_amount=Decimal("100.00"),
            amount=Decimal("100.00"),
            status=Fine.STATUS_UNPAID,
            payment_due_date=today - timedelta(days=15),
        )

        # Before due date -> zero interest
        sync_fine_interest_for_library(
            self.library, Fine=Fine, reference_date=today - timedelta(days=15)
        )
        fine.refresh_from_db()
        self.assertEqual(fine.interest_amount, Decimal("0.00"))
        self.assertEqual(fine.amount, Decimal("100.00"))

        # Monthly basis: 10% over 30 days -> 15 days overdue = ₹5.00
        sync_fine_interest_for_library(self.library, Fine=Fine, reference_date=today)
        fine.refresh_from_db()
        self.assertEqual(fine.interest_amount, Decimal("5.00"))
        self.assertEqual(fine.amount, Decimal("105.00"))

        # Daily basis: 2% per day for 15 days overdue = ₹30.00
        rules = self.library.rules
        rules.fine_interest_basis = "daily"
        rules.fine_interest_rate = Decimal("2.00")
        rules.save()
        sync_fine_interest_for_library(self.library, Fine=Fine, reference_date=today)
        fine.refresh_from_db()
        self.assertEqual(fine.interest_amount, Decimal("30.00"))
        self.assertEqual(fine.amount, Decimal("130.00"))

        # Toggle OFF clears uncollected interest
        rules.enable_fine_interest = False
        rules.save()
        sync_fine_interest_for_library(self.library, Fine=Fine, reference_date=today)
        fine.refresh_from_db()
        self.assertEqual(fine.interest_amount, Decimal("0.00"))
        self.assertEqual(fine.amount, Decimal("100.00"))

    def test_settings_and_subscription_feature_gate_for_fine_interest(self):
        self.assertTrue(Feature.objects.filter(key="fine_interest").exists())

        resp = self.client.post(
            reverse("accounts:settings"),
            {
                "form_type": "fine",
                "max_books_per_member": "5",
                "loan_period_days": "14",
                "renewal_limit": "2",
                "grace_period_days": "0",
                "fine_per_day": "10.00",
                "auto_fine": "on",
                "enable_fine_interest": "on",
                "fine_due_days": "10",
                "fine_interest_rate": "12.50",
                "fine_interest_basis": "monthly",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.library.rules.refresh_from_db()
        self.assertTrue(self.library.rules.enable_fine_interest)
        self.assertEqual(self.library.rules.fine_due_days, 10)
        self.assertEqual(self.library.rules.fine_interest_rate, Decimal("12.50"))
        self.assertEqual(self.library.rules.fine_interest_basis, "monthly")

        # Global lock on Feature disables fine_interest regardless of POST
        feat = Feature.objects.get(key="fine_interest")
        feat.is_globally_locked = True
        feat.global_lock_reason = "Disabled globally"
        feat.save(update_fields=["is_globally_locked", "global_lock_reason"])
        self.client.post(
            reverse("accounts:settings"),
            {
                "form_type": "fine",
                "max_books_per_member": "5",
                "loan_period_days": "14",
                "renewal_limit": "2",
                "grace_period_days": "0",
                "fine_per_day": "10.00",
                "auto_fine": "on",
                "enable_fine_interest": "on",
                "fine_due_days": "10",
                "fine_interest_rate": "12.50",
                "fine_interest_basis": "monthly",
            },
        )
        self.library.rules.refresh_from_db()
        self.assertFalse(self.library.rules.enable_fine_interest)

    @patch("razorpay.Client")
    def test_portal_my_fines_and_razorpay_order_include_accrued_interest(self, mock_client_cls):
        # Ensure active plan permits student portal & fine_interest
        plan = Plan.objects.create(
            name="Pro",
            slug="pro-fine-interest-test",
            tier=Plan.TIER_PRO,
            price=Decimal("499.00"),
            is_active=True,
            is_draft=False,
            duration_days=30,
            allow_student_portal=True,
            feature_catalog_managed=True,
        )
        for key in (
            "student_portal",
            "student_fines",
            "fine_management",
            "fine_interest",
            "payment_management",
            "finance_operations",
            "online_payments",
        ):
            feat = Feature.objects.filter(key=key).first()
            if feat:
                PlanEntitlement.objects.create(plan=plan, feature=feat, is_enabled=True)
        Subscription.objects.create(
            library=self.library,
            plan=plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )

        txn = self._create_overdue_loan(days_overdue=1)
        fine = Fine.objects.create(
            library=self.library,
            transaction=txn,
            fine_type=Fine.TYPE_OVERDUE,
            principal_amount=Decimal("200.00"),
            amount=Decimal("200.00"),
            status=Fine.STATUS_UNPAID,
            payment_due_date=date.today() - timedelta(days=30),
        )

        mock_client = MagicMock()
        mock_client.order.create.return_value = {"id": "order_portal_interest_1"}
        mock_client_cls.return_value = mock_client

        self.client.force_login(self.member_user)
        page_resp = self.client.get(reverse("portal:my_fines"))
        self.assertEqual(page_resp.status_code, 200)
        # 200.00 * 10% for 30 days (1 month) = 20.00 -> Total 220.00
        self.assertContains(page_resp, "Pay Now")
        self.assertContains(page_resp, "220.00")

        order_resp = self.client.post(
            reverse("portal:create_fine_order"),
            {"fine_id": fine.fine_id},
        )
        self.assertEqual(order_resp.status_code, 200)
        payload = order_resp.json()
        self.assertEqual(payload["order_id"], "order_portal_interest_1")
        self.assertEqual(payload["amount"], 22000)  # ₹220.00 in paise

    def test_fine_list_uses_pay_now_original_fine_id_and_razorpay_txn_id(self):
        import re
        from finance.models import Payment as FinePayment

        txn = self._create_overdue_loan(days_overdue=3)
        fine = Fine.objects.create(
            library=self.library,
            transaction=txn,
            fine_type=Fine.TYPE_OVERDUE,
            principal_amount=Decimal("30.00"),
            amount=Decimal("30.00"),
            status=Fine.STATUS_UNPAID,
        )
        # Format: DG + first 3 library letters (ALI) + FINE + 6 digits
        self.assertRegex(fine.fine_id, r"^DGALIFINE\d{6}$")

        # Unpaid state on fine_list: real fine_id shown, Pay Now shown (no Mark Paid), Txn ID blank
        list_resp = self.client.get(reverse("transactions:fine_list"))
        self.assertEqual(list_resp.status_code, 200)
        html = list_resp.content.decode("utf-8")
        self.assertIn(fine.fine_id, html)
        self.assertNotIn(f"#F{fine.id:04d}", html)
        self.assertIn(reverse("finance:process_payment") + f"?fine_id={fine.fine_id}", html)
        self.assertIn("Pay Now", html)
        self.assertNotIn("Mark Paid", html)
        self.assertNotIn("markPaidModal", html)
        row_chunk = html.split(f'data-fine-id="{fine.id}"', 1)[1].split('<td class="td-member">', 1)[0]
        self.assertIn(fine.fine_id, row_chunk)
        self.assertNotIn(f"#{txn.pk}", row_chunk)
        self.assertNotIn("txn-id-link", row_chunk)

        # After Razorpay payment completes, gateway_payment_id updates Fine & fine_list Txn ID column
        payment = FinePayment.objects.create(
            library=self.library,
            fine=fine,
            amount=fine.amount,
            method=FinePayment.METHOD_ONLINE,
            status=FinePayment.STATUS_PENDING,
            gateway_order_id="order_fine_txn_sync",
            receipt_number="RCT-DG-ALI-000999",
        )
        payment.mark_success(gateway_payment_id="pay_RZP99887766")

        fine.refresh_from_db()
        self.assertEqual(fine.status, Fine.STATUS_PAID)
        self.assertEqual(fine.payment_ref, "pay_RZP99887766")

        paid_resp = self.client.get(reverse("transactions:fine_list"))
        self.assertEqual(paid_resp.status_code, 200)
        self.assertContains(paid_resp, "pay_RZP99887766")


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    SECURE_SSL_REDIRECT=False,
)
class ScanToIssueFeatureTests(TestCase):
    """Comprehensive verification for Two-Step Barcode Scan to Issue & Manual Issue preservation."""

    def setUp(self):
        user_model = get_user_model()
        self.admin = user_model.objects.create_user("scan_issue_adm", password="Password123!")
        self.other_admin = user_model.objects.create_user("scan_issue_other", password="Password123!")

        self.library = Library.objects.create(
            user=self.admin,
            library_name="Alipurduar Central Library",
            institute_name="Alipurduar College",
            institute_type="Institution",
            institute_email="apd.scan@example.test",
            address="Station Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.rules = self.library.rules
        self.rules.is_setup_complete = True
        self.rules.borrowing_period = Decimal("14.0000")
        self.rules.student_borrow_limit = 2
        self.rules.late_fine = Decimal("5.00")
        self.rules.save()

        self.other_library = Library.objects.create(
            user=self.other_admin,
            library_name="Other Tenant Library",
            institute_name="Other College",
            institute_type="Institution",
            institute_email="other.scan@example.test",
            address="West Road",
            district="Cooch Behar",
            state="WB",
            country="India",
        )
        self.other_library.rules.is_setup_complete = True
        self.other_library.rules.save()

        self.student = Member.objects.create(
            owner=self.admin,
            role="student",
            member_id="DGST260001",
            roll_number="CS-101",
            first_name="Ayan",
            last_name="Saha",
            email="ayan.scan@example.test",
            phone="9876500001",
            date_of_birth=date(2005, 4, 10),
            gender="M",
            status="active",
        )
        self.inactive_student = Member.objects.create(
            owner=self.admin,
            role="student",
            member_id="DGST260002",
            roll_number="CS-102",
            first_name="Mita",
            last_name="Roy",
            email="mita.scan@example.test",
            phone="9876500002",
            date_of_birth=date(2005, 5, 11),
            gender="F",
            status="inactive",
        )
        self.other_student = Member.objects.create(
            owner=self.admin,
            role="student",
            member_id="DGST260003",
            roll_number="CS-103",
            first_name="Ritu",
            last_name="Sen",
            email="ritu.scan@example.test",
            phone="9876500003",
            date_of_birth=date(2005, 6, 12),
            gender="F",
            status="active",
        )

        self.book = Book.objects.create(
            owner=self.admin,
            isbn="9780201616224",
            title="The Pragmatic Programmer",
            author="Andrew Hunt",
            shelf_location="R-04",
            total_copies=3,
            available_copies=3,
        )
        self.copy1 = BookCopy.objects.create(book=self.book, copy_id="DGALPBK1226001", copy_number=1)
        self.copy2 = BookCopy.objects.create(book=self.book, copy_id="DGALPBK1226002", copy_number=2)
        self.copy3 = BookCopy.objects.create(book=self.book, copy_id="DGALPBK1226003", copy_number=3)
        self.damaged_copy = BookCopy.objects.create(
            book=self.book,
            copy_id="DGALPBK1226004",
            copy_number=4,
            status=BookCopy.Status.DAMAGED,
        )

        self.client.force_login(self.admin)

    def _step1(self, barcode):
        return self.client.get(reverse("transactions:scan_issue_member_api"), {"barcode": barcode})

    def _step2(self, member_barcode, book_barcode):
        return self.client.post(
            reverse("transactions:scan_issue_execute_api"),
            data=f'{{"member_barcode": "{member_barcode}", "book_barcode": "{book_barcode}"}}',
            content_type="application/json",
        )

    def test_dashboard_and_separate_camera_scan_vs_pure_manual_issue_pages(self):
        from pathlib import Path
        from django.conf import settings

        # Dashboard Scan to Issue links to dedicated camera Scan to Issue URL (not ?mode=scan)
        dash = self.client.get(reverse("dashboard:admin_dashboard"))
        self.assertEqual(dash.status_code, 200)
        dash_html = dash.content.decode("utf-8")
        self.assertIn("Scan to Issue", dash_html)
        self.assertIn(reverse("transactions:scan_to_issue"), dash_html)
        self.assertNotIn("?mode=scan", dash_html)

        # 1 & 19. Dedicated Scan to Issue page has camera auto-launch and ZERO manual inputs/buttons
        scan_page = self.client.get(reverse("transactions:scan_to_issue"))
        self.assertEqual(scan_page.status_code, 200)
        scan_html = scan_page.content.decode("utf-8")
        self.assertIn('id="siCameraVideo"', scan_html)
        self.assertIn("scan_issue.js", scan_html)
        scan_main = scan_html.split('class="si-page"', 1)[1].split('id="pickupApprovalModal"', 1)[0]
        self.assertNotIn("<input", scan_main)
        self.assertNotIn("<select", scan_main)
        self.assertNotIn("Confirm Issue", scan_main)
        self.assertNotIn('id="issueBookForm"', scan_main)
        scan_tpl = (Path(settings.BASE_DIR) / "templates" / "transactions" / "scan_issue.html").read_text(encoding="utf-8")
        self.assertNotIn("<input", scan_tpl)
        self.assertNotIn("<select", scan_tpl)

        # Static verification of dual Camera + Hardware Barcode Scanner support & stream cleanup in scan_issue.js
        scan_js = (Path(settings.BASE_DIR) / "static" / "js" / "transactions" / "scan_issue.js").read_text(encoding="utf-8")
        gate_js = (Path(settings.BASE_DIR) / "static" / "js" / "transactions" / "usb_scanner_gate.js").read_text(encoding="utf-8")
        self.assertIn("usb_scanner_gate.js", scan_html)
        self.assertIn('id="siUsbScannerVal"', scan_html)
        self.assertIn('id="siWorkspaceGrid"', scan_html)
        self.assertIn("Not Connected", scan_tpl)
        self.assertIn("startCamera();", scan_js)
        self.assertIn("facingMode: { ideal: 'environment' }", scan_js)
        self.assertIn("BarcodeDetector", scan_js)
        self.assertIn("document.addEventListener('keydown'", scan_js)
        self.assertIn("HW_INTER_KEY_MS = 25", scan_js)
        self.assertIn("DGUsbScannerGate", scan_js)
        self.assertIn("DGScanFeedback", scan_js)
        self.assertIn("playScanFeedback", scan_js)
        self.assertIn("navigator.vibrate", gate_js)
        self.assertIn("AudioContext", gate_js)
        self.assertIn("workspaceGrid.classList.add('is-hidden')", scan_js)
        self.assertIn("workspaceGrid.classList.remove('is-hidden')", scan_js)
        self.assertIn("Issued Duration", scan_js)
        self.assertIn("if (e.repeat)", gate_js)
        self.assertIn("navigator.usb", gate_js)
        self.assertIn("NotAllowedError", scan_js)
        self.assertIn("NotFoundError", scan_js)
        self.assertIn("stopCamera", scan_js)
        self.assertIn("pagehide", scan_js)
        self.assertIn("isDuplicateDetection", scan_js)

        # 17 & 18. Manual Issue page stays manual-confirmation with QR/Barcode search-paste scan buttons
        manual_page = self.client.get(reverse("transactions:issue_book"))
        self.assertEqual(manual_page.status_code, 200)
        manual_html = manual_page.content.decode("utf-8")
        self.assertIn('id="issueBookForm"', manual_html)
        self.assertIn('id="memberIdInput"', manual_html)
        self.assertIn('id="bookCopyIdInput"', manual_html)
        self.assertIn('id="scanMemberQrBtn"', manual_html)
        self.assertIn('id="scanBookQrBtn"', manual_html)
        self.assertIn("qr_scanner.js", manual_html)
        self.assertIn("Confirm Issue", manual_html)
        self.assertNotIn("scanIssueWorkflow", manual_html)
        self.assertNotIn("modeTabScan", manual_html)

        issue_js = (Path(settings.BASE_DIR) / "static" / "js" / "transactions" / "issue_book.js").read_text(encoding="utf-8")
        self.assertIn("scanMemberQrBtn", issue_js)
        self.assertIn("scanBookQrBtn", issue_js)
        self.assertIn("openBarcodeCameraScanner", issue_js)
        self.assertIn("triggerMemberLookup", issue_js)
        self.assertIn("triggerBookLookup", issue_js)

        # Subscription gating check: book_issue required for scan_to_issue
        from subscriptions.middleware import ROUTE_ENTITLEMENTS
        self.assertEqual(ROUTE_ENTITLEMENTS.get("transactions:scan_to_issue"), "book_issue")

    def test_step1_valid_and_invalid_student_barcode(self):
        # 1. Valid Student Barcode
        ok = self._step1(" dgSt260001 ")
        self.assertEqual(ok.status_code, 200)
        data = ok.json()
        self.assertTrue(data["found"])
        self.assertTrue(data["eligible"])
        self.assertEqual(data["member_id"], "DGST260001")
        self.assertEqual(data["name"], "Ayan Saha")
        self.assertEqual(data["roll_number"], "CS-101")

        # 2. Wrong Student Barcode
        bad = self._step1("UNKNOWN-999")
        self.assertEqual(bad.status_code, 404)
        self.assertFalse(bad.json()["found"])
        self.assertFalse(bad.json()["eligible"])

        # Cross-tenant isolation
        self.client.force_login(self.other_admin)
        cross = self._step1("DGST260001")
        self.assertEqual(cross.status_code, 404)

    def test_successful_auto_issue_duplicate_scan_already_issued_and_stock_history(self):
        # 3 & 12. Valid Student + Valid Book Barcode -> automatic issue (201)
        resp = self._step2(self.student.member_id, self.copy1.copy_id)
        self.assertEqual(resp.status_code, 201)
        payload = resp.json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["copy_id"], self.copy1.copy_id)
        self.assertEqual(payload["member_id"], self.student.member_id)
        self.assertEqual(payload["loan_duration_days"], "14")
        self.assertEqual(payload["loan_duration_label"], "14 days")
        self.assertEqual(payload["roll_number"], "CS-101")

        # 13. Transaction History & Stock Update
        txn = Transaction.objects.for_library(self.library).get(pk=payload["transaction_pk"])
        self.assertEqual(txn.status, Transaction.STATUS_ISSUED)
        self.assertEqual(txn.issue_date, date.today())
        self.assertEqual(txn.due_date, date.today() + timedelta(days=14))
        self.copy1.refresh_from_db()
        self.book.refresh_from_db()
        self.assertEqual(self.copy1.status, BookCopy.Status.BORROWED)
        self.assertEqual(self.book.available_copy_count, 2)

        # 4. Wrong Book Barcode (and ISBN must NOT substitute for BookCopy barcode)
        wrong_book = self._step2(self.student.member_id, "WRONG-COPY-999")
        self.assertEqual(wrong_book.status_code, 404)
        isbn_attempt = self._step2(self.student.member_id, self.book.isbn)
        self.assertEqual(isbn_attempt.status_code, 404)

        # 9 & 10. Duplicate Scan / Already Issued Book -> blocked (409), no duplicate transaction
        dup = self._step2(self.student.member_id, self.copy1.copy_id)
        self.assertEqual(dup.status_code, 409)
        other_stu_dup = self._step2(self.other_student.member_id, self.copy1.copy_id)
        self.assertEqual(other_stu_dup.status_code, 409)
        self.assertEqual(Transaction.objects.for_library(self.library).filter(book_copy=self.copy1).count(), 1)

        # 8. Unavailable (Damaged / Held) Book -> blocked (409)
        unavail = self._step2(self.student.member_id, self.damaged_copy.copy_id)
        self.assertEqual(unavail.status_code, 409)

        from portal.models import BookPreBooking
        BookPreBooking.objects.create(
            library=self.library,
            book=self.book,
            book_copy=self.copy2,
            member=self.other_student,
            status=BookPreBooking.STATUS_READY,
            expires_at=date.today() + timedelta(days=2),
        )
        held_attempt = self._step2(self.student.member_id, self.copy2.copy_id)
        self.assertEqual(held_attempt.status_code, 409)

    def test_inactive_limit_overdue_fine_simultaneous_and_manual_issue(self):
        # 5. Inactive Student -> rejected in Step 1 and Step 2
        s1_inactive = self._step1(self.inactive_student.member_id)
        self.assertEqual(s1_inactive.status_code, 200)
        self.assertFalse(s1_inactive.json()["eligible"])
        s2_inactive = self._step2(self.inactive_student.member_id, self.copy1.copy_id)
        self.assertEqual(s2_inactive.status_code, 400)

        # 6. Borrow limit reached (student_borrow_limit = 2)
        self.assertEqual(self._step2(self.student.member_id, self.copy1.copy_id).status_code, 201)
        self.assertEqual(self._step2(self.student.member_id, self.copy2.copy_id).status_code, 201)
        self.assertFalse(self._step1(self.student.member_id).json()["eligible"])
        over_limit = self._step2(self.student.member_id, self.copy3.copy_id)
        self.assertEqual(over_limit.status_code, 400)
        self.assertIn("borrow limit", over_limit.json()["error"].lower())

        # 7. Outstanding Fine or Overdue Loan on other_student
        t_other = Transaction.objects.create(
            library=self.library,
            member=self.other_student,
            book=self.book,
            book_copy=self.copy3,
            issue_date=date.today() - timedelta(days=10),
            due_date=date.today() - timedelta(days=1),
            status=Transaction.STATUS_OVERDUE,
        )
        Fine.objects.create(
            library=self.library,
            transaction=t_other,
            fine_type=Fine.TYPE_OVERDUE,
            principal_amount=Decimal("25.00"),
            amount=Decimal("25.00"),
            status=Fine.STATUS_UNPAID,
        )
        self.assertFalse(self._step1(self.other_student.member_id).json()["eligible"])
        extra_copy = BookCopy.objects.create(book=self.book, copy_id="DGALPBK1226005", copy_number=5)
        blocked_fine = self._step2(self.other_student.member_id, extra_copy.copy_id)
        self.assertEqual(blocked_fine.status_code, 400)

        # 11. Simultaneous / back-to-back two requests for same copy -> only 1 succeeds
        clean_student = Member.objects.create(
            owner=self.admin,
            role="student",
            member_id="DGST260004",
            first_name="Kiran",
            last_name="Pal",
            email="kiran.scan@example.test",
            phone="9876500004",
            date_of_birth=date(2005, 7, 15),
            gender="M",
            status="active",
        )
        r1 = self._step2(clean_student.member_id, extra_copy.copy_id)
        r2 = self._step2(clean_student.member_id, extra_copy.copy_id)
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 409)
        self.assertEqual(Transaction.objects.filter(book_copy=extra_copy).count(), 1)

        # 12b. Manual Issue workflow still works intact
        manual_copy = BookCopy.objects.create(book=self.book, copy_id="DGALPBK1226006", copy_number=6)
        manual_resp = self.client.post(
            reverse("transactions:issue_book"),
            {
                "member": clean_student.pk,
                "book": self.book.pk,
                "book_copy": manual_copy.pk,
                "issue_date": date.today().isoformat(),
                "notes": "Manual workflow check",
            },
        )
        self.assertEqual(manual_resp.status_code, 302)
        manual_copy.refresh_from_db()
        self.assertEqual(manual_copy.status, BookCopy.Status.BORROWED)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    SECURE_SSL_REDIRECT=False,
)
class ScanToReturnFeatureTests(TestCase):
    """Comprehensive verification for Two-Step Barcode Scan to Return & Condition Lists."""

    def setUp(self):
        user_model = get_user_model()
        self.admin = user_model.objects.create_user("scan_ret_adm", password="Password123!")
        self.other_admin = user_model.objects.create_user("scan_ret_other", password="Password123!")

        self.library = Library.objects.create(
            user=self.admin,
            library_name="Buxa Central Library",
            institute_name="Buxa College",
            institute_type="Institution",
            institute_email="buxa.ret@example.test",
            address="College More",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.library.rules.is_setup_complete = True
        self.library.rules.save()

        self.other_library = Library.objects.create(
            user=self.other_admin,
            library_name="Other Return Lib",
            institute_name="Other College",
            institute_type="Institution",
            institute_email="other.ret@example.test",
            address="West Road",
            district="Darjeeling",
            state="WB",
            country="India",
        )
        self.other_library.rules.is_setup_complete = True
        self.other_library.rules.save()

        self.stu1 = Member.objects.create(
            owner=self.admin,
            role="student",
            member_id="DGRETST01",
            roll_number="ROLL-11",
            first_name="Neha",
            last_name="Sharma",
            email="neha.ret@example.test",
            phone="9876511101",
            date_of_birth=date(2005, 1, 10),
            gender="F",
            status="active",
        )
        self.stu2 = Member.objects.create(
            owner=self.admin,
            role="student",
            member_id="DGRETST02",
            roll_number="ROLL-12",
            first_name="Kabir",
            last_name="Ali",
            email="kabir.ret@example.test",
            phone="9876511102",
            date_of_birth=date(2005, 2, 11),
            gender="M",
            status="active",
        )

        self.book = Book.objects.create(
            owner=self.admin,
            isbn="9780134685991",
            title="Effective Java",
            author="Joshua Bloch",
            price=Decimal("850.00"),
            shelf_location="J-02",
            total_copies=4,
            available_copies=4,
        )
        self.copy_good = BookCopy.objects.create(book=self.book, copy_id="DGBUXBK1226001", copy_number=1)
        self.copy_dmg = BookCopy.objects.create(book=self.book, copy_id="DGBUXBK1226002", copy_number=2)
        self.copy_lost = BookCopy.objects.create(book=self.book, copy_id="DGBUXBK1226003", copy_number=3)
        self.copy_manual = BookCopy.objects.create(book=self.book, copy_id="DGBUXBK1226004", copy_number=4)

        self.client.force_login(self.admin)

        # Issue all 4 copies cleanly via Scan to Issue
        for stu, cp in (
            (self.stu1, self.copy_good),
            (self.stu1, self.copy_dmg),
            (self.stu2, self.copy_lost),
            (self.stu2, self.copy_manual),
        ):
            r = self.client.post(
                reverse("transactions:scan_issue_execute_api"),
                data=f'{{"member_barcode": "{stu.member_id}", "book_barcode": "{cp.copy_id}"}}',
                content_type="application/json",
            )
            self.assertEqual(r.status_code, 201)

    def _step1(self, barcode):
        return self.client.get(reverse("transactions:scan_return_member_api"), {"barcode": barcode})

    def _step2(self, member_barcode, book_barcode):
        return self.client.get(
            reverse("transactions:scan_return_book_api"),
            {"member_barcode": member_barcode, "book_barcode": book_barcode},
        )

    def _step3(self, member_barcode, book_barcode, condition):
        return self.client.post(
            reverse("transactions:scan_return_execute_api"),
            data=f'{{"member_barcode": "{member_barcode}", "book_barcode": "{book_barcode}", "condition": "{condition}"}}',
            content_type="application/json",
        )

    def test_dashboard_and_validation_rules(self):
        from pathlib import Path
        from django.conf import settings

        dash = self.client.get(reverse("dashboard:admin_dashboard"))
        self.assertContains(dash, "Scan to Return")
        self.assertContains(dash, reverse("transactions:scan_to_return"))

        # Scan to Return page has Camera + USB Scanner Gate, Search-Only Mode, and ZERO manual inputs
        sr_resp = self.client.get(reverse("transactions:scan_to_return"))
        self.assertEqual(sr_resp.status_code, 200)
        sr_html = sr_resp.content.decode("utf-8")
        self.assertIn('id="srCameraVideo"', sr_html)
        self.assertIn('id="srExtScannerVal"', sr_html)
        self.assertIn('id="srLookupCard"', sr_html)
        self.assertIn("SCAN_RETURN_LOOKUP_URL", sr_html)
        sr_main = sr_html.split('class="sr-page"', 1)[1].split('id="srListsContainer"', 1)[0]
        self.assertNotIn("<input", sr_main)
        self.assertNotIn("<select", sr_main)
        sr_tpl = (Path(settings.BASE_DIR) / "templates" / "transactions" / "scan_return.html").read_text(encoding="utf-8")
        self.assertNotIn("<input", sr_tpl)
        self.assertNotIn("<select", sr_tpl)

        sr_js = (Path(settings.BASE_DIR) / "static" / "js" / "transactions" / "scan_return.js").read_text(encoding="utf-8")
        self.assertIn("usb_scanner_gate.js", sr_html)
        self.assertIn("Not Connected", sr_tpl)
        self.assertNotIn("Ready (HID Mode)", sr_tpl)
        self.assertIn("startCamera();", sr_js)
        self.assertIn("facingMode: { ideal: 'environment' }", sr_js)
        self.assertIn("document.addEventListener('keydown'", sr_js)
        self.assertIn("HW_INTER_KEY_MS = 25", sr_js)
        self.assertIn("HW_MIN_LENGTH = 4", sr_js)
        self.assertIn("DGUsbScannerGate", sr_js)
        self.assertIn("DGScanFeedback", sr_js)
        self.assertIn("playScanFeedback('scan-ok')", sr_js)
        self.assertIn("playScanFeedback('error')", sr_js)
        self.assertIn("window.location.assign(data.return_url)", sr_js)
        self.assertIn("isDuplicateDetection", sr_js)
        self.assertIn("NotAllowedError", sr_js)
        self.assertIn("stopCamera", sr_js)

        # Single-Scan Book QR / Barcode lookup redirects straight to Return Page
        lookup_ok = self.client.get(reverse("transactions:scan_lookup_api"), {"code": self.copy_good.copy_id})
        self.assertEqual(lookup_ok.status_code, 200)
        lk = lookup_ok.json()
        self.assertTrue(lk["found"])
        self.assertTrue(lk["active_loan"])
        expected_txn = Transaction.objects.for_library(self.library).get(book_copy=self.copy_good, status=Transaction.STATUS_ISSUED)
        self.assertEqual(lk["return_url"], reverse("transactions:return_book", args=[expected_txn.pk]))
        ret_page = self.client.get(lk["return_url"])
        self.assertEqual(ret_page.status_code, 200)
        self.assertContains(ret_page, "Confirm Return")

        # Lookup also resolves QR JSON/URL encoding and rejects unknown/other-tenant codes
        lookup_json = self.client.get(reverse("transactions:scan_lookup_api"), {"code": f'{{"copy_id": "{self.copy_good.copy_id}"}}'})
        self.assertEqual(lookup_json.status_code, 200)
        self.assertEqual(lookup_json.json()["return_url"], lk["return_url"])
        self.assertEqual(self.client.get(reverse("transactions:scan_lookup_api"), {"code": "UNKNOWN-COPY-404"}).status_code, 404)

        self.client.force_login(self.other_admin)
        self.assertEqual(self.client.get(reverse("transactions:scan_lookup_api"), {"code": self.copy_good.copy_id}).status_code, 404)
        self.client.force_login(self.admin)

        from subscriptions.middleware import ROUTE_ENTITLEMENTS
        self.assertEqual(ROUTE_ENTITLEMENTS.get("transactions:scan_lookup_api"), "book_return")

        # Manual Return page remains pure Manual Return (no camera, scanner input, or scan button)
        manual_txn = Transaction.objects.for_library(self.library).get(book_copy=self.copy_manual, status=Transaction.STATUS_ISSUED)
        mr_html = self.client.get(reverse("transactions:return_book", args=[manual_txn.pk])).content.decode("utf-8")
        self.assertIn('id="returnForm"', mr_html)
        self.assertIn('id="conditionOptions"', mr_html)
        self.assertNotIn("returnVerifyScanInput", mr_html)
        self.assertNotIn("scanReturnCopyBtn", mr_html)
        self.assertNotIn("dg-scanner-panel", mr_html)
        self.assertNotIn("qr_scanner.js", mr_html)

        # Transactions list no longer has the legacy quick Scan Return button/modal beside Issue Book
        tx_list_html = self.client.get(reverse("transactions:transaction_list")).content.decode("utf-8")
        self.assertNotIn("quickScanReturnBtn", tx_list_html)
        self.assertNotIn("quickScanModal", tx_list_html)

        # 1 & 2. Student barcode valid vs invalid
        ok_stu = self._step1(self.stu1.member_id)
        self.assertEqual(ok_stu.status_code, 200)
        self.assertEqual(ok_stu.json()["roll_number"], "ROLL-11")
        self.assertEqual(self._step1("NO-SUCH-MEMBER").status_code, 404)

        # 3 & 4. Valid vs Wrong Book Barcode
        ok_book = self._step2(self.stu1.member_id, self.copy_good.copy_id)
        self.assertEqual(ok_book.status_code, 200)
        self.assertTrue(ok_book.json()["valid"])
        self.assertEqual(ok_book.json()["book_id"], self.book.pk)
        self.assertEqual(ok_book.json()["book_price"], "850.00")
        self.assertEqual(ok_book.json()["overdue_fine"], "0.00")
        self.assertEqual(self._step2(self.stu1.member_id, "BAD-BOOK-000").status_code, 404)

        # 5. Attempting to return a book issued to ANOTHER student -> 403 rejected
        wrong_owner_s2 = self._step2(self.stu1.member_id, self.copy_lost.copy_id)
        self.assertEqual(wrong_owner_s2.status_code, 403)
        wrong_owner_s3 = self._step3(self.stu1.member_id, self.copy_lost.copy_id, "good")
        self.assertEqual(wrong_owner_s3.status_code, 403)

    def test_good_damaged_lost_mutual_exclusivity_no_payment_and_manual_return_intact(self):
        # All 4 copies initially borrowed -> available = 0
        self.book.refresh_from_db()
        self.assertEqual(self.book.available_copy_count, 0)

        # 7 & 11 & 15. GOOD condition (on time) -> Returned + Available List + stock +1 + no fine
        res_good = self._step3(self.stu1.member_id, self.copy_good.copy_id, "good")
        self.assertEqual(res_good.status_code, 200)
        p_good = res_good.json()
        self.assertTrue(p_good["success"])
        self.assertEqual(p_good["transaction_status"], "Returned")
        self.assertEqual(p_good["copy_status_code"], BookCopy.Status.AVAILABLE)
        self.assertFalse(p_good["requires_payment"])
        self.assertEqual(p_good["payment_url"], "")

        self.copy_good.refresh_from_db()
        self.book.refresh_from_db()
        self.assertEqual(self.copy_good.status, BookCopy.Status.AVAILABLE)
        self.assertEqual(self.book.available_copy_count, 1)

        # 6 & 10. Duplicate / Already Returned scan blocked (409 on both APIs and scan_lookup_api)
        self.assertEqual(self.client.get(reverse("transactions:scan_lookup_api"), {"code": self.copy_good.copy_id}).status_code, 409)
        self.assertEqual(self._step2(self.stu1.member_id, self.copy_good.copy_id).status_code, 409)
        self.assertEqual(self._step3(self.stu1.member_id, self.copy_good.copy_id, "good").status_code, 409)

        # 8 & 12. DAMAGED condition -> Returned + ONLY Damage List + Unpaid Fine (book price) + Pay Now / Pay Later URL
        res_dmg = self._step3(self.stu1.member_id, self.copy_dmg.copy_id, "damaged")
        self.assertEqual(res_dmg.status_code, 200)
        p_dmg = res_dmg.json()
        self.assertEqual(p_dmg["transaction_status"], "Returned")
        self.assertEqual(p_dmg["copy_status_code"], BookCopy.Status.DAMAGED)
        self.assertTrue(p_dmg["requires_payment"])
        self.assertEqual(p_dmg["damage_charge"], "850.00")
        self.assertEqual(p_dmg["total_fine"], "850.00")
        self.assertTrue(p_dmg["fine_id"])
        self.assertIn(p_dmg["fine_id"], p_dmg["payment_url"])
        pay_screen = self.client.get(p_dmg["payment_url"])
        self.assertEqual(pay_screen.status_code, 200)
        self.assertContains(pay_screen, p_dmg["fine_id"])

        self.copy_dmg.refresh_from_db()
        self.book.refresh_from_db()
        self.assertEqual(self.copy_dmg.status, BookCopy.Status.DAMAGED)
        self.assertEqual(self.book.available_copy_count, 1)
        txn_dmg = Transaction.objects.get(pk=p_dmg["transaction_pk"])
        self.assertEqual(txn_dmg.return_condition, Transaction.CONDITION_DAMAGED)
        self.assertEqual(txn_dmg.damage_charge, Decimal("850.00"))
        dmg_fines = Fine.objects.for_library(self.library).filter(transaction=txn_dmg)
        self.assertEqual(dmg_fines.count(), 1)
        self.assertEqual(dmg_fines.first().fine_type, Fine.TYPE_DAMAGE)
        self.assertEqual(dmg_fines.first().amount, Decimal("850.00"))
        self.assertEqual(dmg_fines.first().status, Fine.STATUS_UNPAID)

        # 9 & 13. LOST condition -> Lost + ONLY Lost List + MissingBook + Unpaid Fine (book price) + Pay Now URL
        res_lost = self._step3(self.stu2.member_id, self.copy_lost.copy_id, "lost")
        self.assertEqual(res_lost.status_code, 200)
        p_lost = res_lost.json()
        self.assertEqual(p_lost["transaction_status"], "Lost")
        self.assertEqual(p_lost["copy_status_code"], BookCopy.Status.LOST)
        self.assertTrue(p_lost["requires_payment"])
        self.assertEqual(p_lost["damage_charge"], "850.00")
        self.assertEqual(p_lost["total_fine"], "850.00")
        self.assertIn(p_lost["fine_id"], p_lost["payment_url"])

        self.copy_lost.refresh_from_db()
        self.book.refresh_from_db()
        self.assertEqual(self.copy_lost.status, BookCopy.Status.LOST)
        self.assertEqual(self.book.available_copy_count, 1)
        txn_lost = Transaction.objects.get(pk=p_lost["transaction_pk"])
        self.assertEqual(txn_lost.status, Transaction.STATUS_LOST)
        self.assertEqual(txn_lost.damage_charge, Decimal("850.00"))
        lost_fines = Fine.objects.for_library(self.library).filter(transaction=txn_lost)
        self.assertEqual(lost_fines.count(), 1)
        self.assertEqual(lost_fines.first().fine_type, Fine.TYPE_LOST)
        self.assertEqual(lost_fines.first().amount, Decimal("850.00"))
        self.assertEqual(lost_fines.first().status, Fine.STATUS_UNPAID)
        self.assertEqual(txn_lost.missing_record.status, "lost")
        self.assertEqual(txn_lost.missing_record.penalty_amount, Decimal("850.00"))

        # Already Damaged & Already Lost copies blocked from duplicate return/loss processing
        self.assertEqual(self._step2(self.stu1.member_id, self.copy_dmg.copy_id).status_code, 409)
        self.assertEqual(self._step3(self.stu1.member_id, self.copy_dmg.copy_id, "good").status_code, 409)
        self.assertEqual(self._step2(self.stu2.member_id, self.copy_lost.copy_id).status_code, 409)
        self.assertEqual(self._step3(self.stu2.member_id, self.copy_lost.copy_id, "lost").status_code, 409)

        # Verify each of the 3 panels contains ONLY its own status copies (mutual exclusivity)
        page_avail = self.client.get(reverse("transactions:scan_to_return") + "?list=available").content.decode("utf-8")
        panel_avail = page_avail.split('data-list-panel="available"', 1)[1].split('data-list-panel="damaged"', 1)[0]
        panel_dmg = page_avail.split('data-list-panel="damaged"', 1)[1].split('data-list-panel="lost"', 1)[0]
        panel_lost = page_avail.split('data-list-panel="lost"', 1)[1].split('data-list-panel="history"', 1)[0]

        self.assertIn(self.copy_good.copy_id, panel_avail)
        self.assertNotIn(self.copy_dmg.copy_id, panel_avail)
        self.assertNotIn(self.copy_lost.copy_id, panel_avail)

        self.assertIn(self.copy_dmg.copy_id, panel_dmg)
        self.assertNotIn(self.copy_good.copy_id, panel_dmg)
        self.assertNotIn(self.copy_lost.copy_id, panel_dmg)

        self.assertIn(self.copy_lost.copy_id, panel_lost)
        self.assertNotIn(self.copy_good.copy_id, panel_lost)
        self.assertNotIn(self.copy_dmg.copy_id, panel_lost)

        # 16. Manual Return remains 100% intact and working
        manual_txn = Transaction.objects.for_library(self.library).get(book_copy=self.copy_manual, status=Transaction.STATUS_ISSUED)
        man_resp = self.client.post(
            reverse("transactions:return_book", args=[manual_txn.pk]),
            {"transaction_id": manual_txn.pk, "return_date": date.today().isoformat(), "condition": "good"},
        )
        self.assertEqual(man_resp.status_code, 302)
        manual_txn.refresh_from_db()
        self.copy_manual.refresh_from_db()
        self.assertEqual(manual_txn.status, Transaction.STATUS_RETURNED)
        self.assertEqual(self.copy_manual.status, BookCopy.Status.AVAILABLE)


