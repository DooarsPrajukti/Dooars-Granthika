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
