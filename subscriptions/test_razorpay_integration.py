"""Comprehensive mocked unit/integration tests for Razorpay Test Mode payments."""

import hashlib
import hmac
import json
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Library, Subscription as AccountSubscription
from books.models import Book
from finance.models import Fine, Payment as FinePayment, PaymentSettings
from finance.razorpay_config import get_razorpay_credentials, verify_razorpay_webhook_signature
from members.models import Member, MemberRegistrationRequest
from subscriptions.models import Payment as SubscriptionPayment, Plan, Subscription
from superuser.models import BillingTransaction
from transactions.models import Transaction


class _FakeUtility:
    def __init__(self, *, valid_signature=True):
        self.valid_signature = valid_signature

    def verify_payment_signature(self, payload):
        if not self.valid_signature:
            raise ValueError("Invalid signature")
        if not (payload.get("razorpay_order_id") and payload.get("razorpay_payment_id") and payload.get("razorpay_signature")):
            raise ValueError("Missing signature payload")


class _FakeOrderAPI:
    def __init__(self, *, order_id="order_test_123", order_status="paid", amount_paid=99900, currency="INR", payments=None):
        self.order_id = order_id
        self.order_status = order_status
        self.amount_paid = amount_paid
        self.currency = currency
        self.created_calls = []
        self._payments = payments

    def create(self, data):
        self.created_calls.append(data)
        return {
            "id": self.order_id,
            "amount": data["amount"],
            "currency": data.get("currency", "INR"),
            "status": "created",
        }

    def fetch(self, order_id):
        return {
            "id": order_id,
            "amount": self.amount_paid,
            "amount_paid": self.amount_paid,
            "currency": self.currency,
            "status": self.order_status,
        }

    def payments(self, order_id):
        return {"items": self._payments if self._payments is not None else []}


class _FakePaymentAPI:
    def __init__(self, *, payment_id="pay_test_123", order_id="order_test_123", status="captured", amount=99900, currency="INR", after_capture_status="captured"):
        self.payment_id = payment_id
        self.order_id = order_id
        self.status = status
        self.amount = amount
        self.currency = currency
        self.after_capture_status = after_capture_status
        self.captured_calls = []

    def fetch(self, payment_id):
        return {
            "id": payment_id,
            "order_id": self.order_id,
            "status": self.status,
            "amount": self.amount,
            "currency": self.currency,
            "method": "upi",
            "captured": self.status == "captured",
            "error_description": "Test card declined" if self.status == "failed" else "",
        }

    def capture(self, payment_id, amount, options=None):
        self.captured_calls.append((payment_id, amount, options))
        self.status = self.after_capture_status
        return self.fetch(payment_id)


def _make_fake_client(*, valid_signature=True, order_id="order_test_123", payment_id="pay_test_123",
                      payment_status="captured", order_status="paid", amount_paise=99900,
                      currency="INR", after_capture_status="captured", order_payments=None):
    order_api = _FakeOrderAPI(
        order_id=order_id,
        order_status=order_status,
        amount_paid=amount_paise if order_status == "paid" else 0,
        currency=currency,
        payments=order_payments,
    )
    payment_api = _FakePaymentAPI(
        payment_id=payment_id,
        order_id=order_id,
        status=payment_status,
        amount=amount_paise,
        currency=currency,
        after_capture_status=after_capture_status,
    )
    return SimpleNamespace(
        utility=_FakeUtility(valid_signature=valid_signature),
        order=order_api,
        payment=payment_api,
    )


@override_settings(
    SECURE_SSL_REDIRECT=False,
    RAZORPAY_TEST_MODE=True,
    RAZORPAY_KEY_ID="rzp_test_FakePlatformKey123",
    RAZORPAY_KEY_SECRET="test_platform_secret_value",
    RAZORPAY_WEBHOOK_SECRET="whsec_test_platform_only",
)
class RazorpayTestModeIntegrationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin_a = User.objects.create_user(username="libadmin_a", password="pw", email="a@example.com")
        self.library_a = Library.objects.create(
            user=self.admin_a,
            library_name="Library Alpha",
            institute_name="Institute Alpha",
            institute_type="rural_urban_library",
            institute_email="a@example.com",
            phone_number="+919876543210",
            address="Street 1",
            district="Alipurduar",
            state="West Bengal",
            country="India",
        )
        self.admin_b = User.objects.create_user(username="libadmin_b", password="pw", email="b@example.com")
        self.library_b = Library.objects.create(
            user=self.admin_b,
            library_name="Library Beta",
            institute_name="Institute Beta",
            institute_type="rural_urban_library",
            institute_email="b@example.com",
            phone_number="+919876543211",
            address="Street 2",
            district="Cooch Behar",
            state="West Bengal",
            country="India",
        )

        self.free_plan = Plan.objects.create(
            name="Free",
            slug="free",
            tier="free",
            price=Decimal("0.00"),
            is_free=True,
            is_active=True,
            is_draft=False,
            duration_days=365,
            max_members=25,
            max_books=100,
        )
        self.pro_plan = Plan.objects.create(
            name="Pro",
            slug="pro",
            tier="pro",
            price=Decimal("999.00"),
            is_free=False,
            is_active=True,
            is_draft=False,
            duration_days=30,
            max_members=500,
            max_books=5000,
        )
        self.sub_a = Subscription.objects.create(
            library=self.library_a,
            plan=self.free_plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today() - timedelta(days=5),
            expiry_date=date.today() + timedelta(days=360),
        )
        self.client.force_login(self.admin_a)

    def _create_member_and_fine(self, library, user, suffix="1", amount=Decimal("75.00")):
        member_user = User.objects.create_user(username=f"member_{suffix}", password="pw", email=f"m{suffix}@example.com")
        member = Member.objects.create(
            owner=user,
            user=member_user,
            first_name="Riya",
            last_name=f"Das{suffix}",
            date_of_birth=date(2000, 1, 1),
            email=f"m{suffix}@example.com",
            phone=f"987654320{suffix}",
            status="active",
        )
        book = Book.objects.create(owner=user, title=f"Sample Book {suffix}", author="Author X", isbn=f"97800000000{suffix}")
        txn = Transaction.objects.create(
            library=library,
            member=member,
            book=book,
            issue_date=date.today() - timedelta(days=10),
            due_date=date.today() - timedelta(days=5),
        )
        fine = Fine.objects.create(
            library=library,
            transaction=txn,
            fine_type=Fine.TYPE_OVERDUE,
            amount=amount,
            status=Fine.STATUS_UNPAID,
            member_name=member.full_name,
            member_id_snapshot=member.member_id,
            book_title=book.title,
        )
        return member_user, member, fine

    # ── Test Mode Key Validation ─────────────────────────────────────────────

    @override_settings(RAZORPAY_TEST_MODE=True, RAZORPAY_KEY_ID="rzp_live_ShouldBeBlocked", RAZORPAY_KEY_SECRET="sec")
    def test_live_keys_blocked_when_test_mode_active(self):
        creds = get_razorpay_credentials(self.library_a, platform_only=True)
        self.assertFalse(creds.is_configured())
        self.assertEqual(creds.error_code, "live_key_blocked")

        resp = self.client.post(
            reverse("subscriptions:checkout", kwargs={"plan_slug": self.pro_plan.slug}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp.status_code, 503)
        self.assertIn("Test Mode", resp.json()["error"])

    @override_settings(RAZORPAY_TEST_MODE=True, RAZORPAY_KEY_ID="", RAZORPAY_KEY_SECRET="")
    def test_missing_credentials_returns_503(self):
        resp = self.client.post(
            reverse("subscriptions:checkout", kwargs={"plan_slug": self.pro_plan.slug}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp.status_code, 503)

    # ── Checkout UI + Order Creation + Verification Success ──────────────────

    def test_checkout_page_shows_test_mode_notice_and_no_secret(self):
        resp = self.client.get(reverse("subscriptions:checkout", kwargs={"plan_slug": self.pro_plan.slug}))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("Test Mode — No Real Money Will Be Charged.", html)
        self.assertNotIn("test_platform_secret_value", html)
        self.assertNotIn("whsec_test_platform_only", html)

    @patch("razorpay.Client")
    def test_subscription_upgrade_order_verify_and_idempotent_callback(self, mock_client_cls):
        fake_client = _make_fake_client(order_id="order_sub_101", payment_id="pay_sub_101", amount_paise=99900)
        mock_client_cls.return_value = fake_client

        # 1. Create order (platform_only ignores tenant live/custom keys)
        ps = PaymentSettings.objects.create(
            library=self.library_a,
            key_id="rzp_test_TenantOwnKey123",
            is_active=True,
        )
        ps.key_secret = "tenant_secret"
        ps.save()
        create_resp = self.client.post(
            reverse("subscriptions:checkout", kwargs={"plan_slug": self.pro_plan.slug}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(create_resp.status_code, 200)
        data = create_resp.json()
        self.assertEqual(data["order_id"], "order_sub_101")
        self.assertEqual(data["amount"], 99900)
        self.assertEqual(data["currency"], "INR")
        self.assertEqual(data["key_id"], "rzp_test_FakePlatformKey123")
        self.assertTrue(data["test_mode"])

        # 2. Verify callback succeeds -> activates subscription & syncs AccountSubscription & BillingTransaction
        verify_resp = self.client.post(
            data["verify_url"],
            {
                "razorpay_order_id": "order_sub_101",
                "razorpay_payment_id": "pay_sub_101",
                "razorpay_signature": "sig_valid",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(verify_resp.status_code, 200)
        self.assertTrue(verify_resp.json()["ok"])

        self.sub_a.refresh_from_db()
        self.assertEqual(self.sub_a.plan, self.pro_plan)
        self.assertEqual(self.sub_a.status, Subscription.STATUS_ACTIVE)
        acc_sub = AccountSubscription.objects.get(library=self.library_a)
        self.assertEqual(acc_sub.plan, "pro")
        self.assertEqual(BillingTransaction.objects.filter(library=self.library_a).count(), 1)

        # 3. Duplicate verify callback does NOT create duplicate BillingTransaction
        dup_resp = self.client.post(
            data["verify_url"],
            {
                "razorpay_order_id": "order_sub_101",
                "razorpay_payment_id": "pay_sub_101",
                "razorpay_signature": "sig_valid",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(dup_resp.status_code, 200)
        self.assertEqual(BillingTransaction.objects.filter(library=self.library_a).count(), 1)

        # 4. Status page displays Order ID, Payment ID, Library Name
        status_resp = self.client.get(data["status_url"])
        self.assertEqual(status_resp.status_code, 200)
        status_html = status_resp.content.decode("utf-8")
        self.assertIn("order_sub_101", status_html)
        self.assertIn("pay_sub_101", status_html)
        self.assertIn("Library Alpha", status_html)

    @patch("razorpay.Client")
    def test_invalid_signature_rejected_and_does_not_activate(self, mock_client_cls):
        mock_client_cls.return_value = _make_fake_client(
            valid_signature=False, order_id="order_bad_sig", payment_id="pay_bad_sig", amount_paise=99900
        )
        create_resp = self.client.post(
            reverse("subscriptions:checkout", kwargs={"plan_slug": self.pro_plan.slug}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        data = create_resp.json()
        verify_resp = self.client.post(
            data["verify_url"],
            {
                "razorpay_order_id": "order_bad_sig",
                "razorpay_payment_id": "pay_bad_sig",
                "razorpay_signature": "forged_signature",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(verify_resp.status_code, 400)
        self.sub_a.refresh_from_db()
        self.assertEqual(self.sub_a.plan, self.free_plan)
        self.assertEqual(BillingTransaction.objects.filter(library=self.library_a).count(), 0)

    @patch("razorpay.Client")
    def test_uncaptured_or_wrong_amount_payment_rejected(self, mock_client_cls):
        # Amount mismatch from gateway response
        mock_client_cls.return_value = _make_fake_client(
            valid_signature=True, order_id="order_mismatch", payment_id="pay_mismatch", amount_paise=100
        )
        create_resp = self.client.post(
            reverse("subscriptions:checkout", kwargs={"plan_slug": self.pro_plan.slug}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        data = create_resp.json()
        verify_resp = self.client.post(
            data["verify_url"],
            {
                "razorpay_order_id": "order_mismatch",
                "razorpay_payment_id": "pay_mismatch",
                "razorpay_signature": "sig_ok",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(verify_resp.status_code, 400)
        self.sub_a.refresh_from_db()
        self.assertEqual(self.sub_a.plan, self.free_plan)

    @patch("razorpay.Client")
    def test_authorized_payment_is_captured_then_activated(self, mock_client_cls):
        fake_client = _make_fake_client(
            order_id="order_auth",
            payment_id="pay_auth",
            payment_status="authorized",
            after_capture_status="captured",
            order_status="paid",
            amount_paise=99900,
        )
        mock_client_cls.return_value = fake_client
        data = self.client.post(
            reverse("subscriptions:checkout", kwargs={"plan_slug": self.pro_plan.slug}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        ).json()
        verify_resp = self.client.post(
            data["verify_url"],
            {"razorpay_order_id": "order_auth", "razorpay_payment_id": "pay_auth", "razorpay_signature": "sig"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(verify_resp.status_code, 200)
        self.assertEqual(len(fake_client.payment.captured_calls), 1)
        self.sub_a.refresh_from_db()
        self.assertEqual(self.sub_a.plan, self.pro_plan)

    @patch("razorpay.Client")
    def test_cancelled_and_failed_checkout_marks_payment_failed_and_keeps_free_plan(self, mock_client_cls):
        mock_client_cls.return_value = _make_fake_client(order_id="order_cancel_1", amount_paise=99900)
        data = self.client.post(
            reverse("subscriptions:checkout", kwargs={"plan_slug": self.pro_plan.slug}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        ).json()

        abort_resp = self.client.post(
            data["abort_url"],
            {"outcome": "cancelled", "reason": "User closed checkout popup"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(abort_resp.status_code, 200)
        payment = SubscriptionPayment.objects.get(payment_id=data["payment_id"])
        self.assertEqual(payment.status, SubscriptionPayment.STATUS_FAILED)
        self.assertEqual(payment.gateway_response.get("stage"), "cancelled")
        self.sub_a.refresh_from_db()
        self.assertEqual(self.sub_a.plan, self.free_plan)

        status_html = self.client.get(data["status_url"]).content.decode("utf-8")
        self.assertIn("Payment Cancelled", status_html)
        self.assertIn("Test Mode — No Real Money Will Be Charged.", status_html)

    @patch("razorpay.Client")
    def test_reconcile_recovers_pending_payment_captured_at_razorpay(self, mock_client_cls):
        fake_client = _make_fake_client(
            order_id="order_reconcile_1",
            payment_id="pay_reconcile_1",
            order_status="paid",
            amount_paise=99900,
            order_payments=[{
                "id": "pay_reconcile_1",
                "order_id": "order_reconcile_1",
                "status": "captured",
                "amount": 99900,
                "currency": "INR",
                "method": "card",
            }],
        )
        mock_client_cls.return_value = fake_client
        data = self.client.post(
            reverse("subscriptions:checkout", kwargs={"plan_slug": self.pro_plan.slug}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        ).json()

        # Simulate browser closed before verify callback finished -> status still pending
        reconcile_url = reverse("subscriptions:payment_reconcile", kwargs={"payment_id": data["payment_id"]})
        resp = self.client.post(reconcile_url)
        self.assertEqual(resp.status_code, 302)
        self.sub_a.refresh_from_db()
        self.assertEqual(self.sub_a.plan, self.pro_plan)

    def test_multi_tenant_isolation_for_subscription_payment(self):
        payment_a = SubscriptionPayment.objects.create(
            library=self.library_a,
            plan=self.pro_plan,
            amount=self.pro_plan.price,
            gateway_order_id="order_tenant_a",
            status=SubscriptionPayment.STATUS_PENDING,
        )
        self.client.force_login(self.admin_b)
        self.assertEqual(
            self.client.get(reverse("subscriptions:payment_status", kwargs={"payment_id": payment_a.payment_id})).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(reverse("subscriptions:payment_verify", kwargs={"payment_id": payment_a.payment_id})).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(reverse("subscriptions:payment_abort", kwargs={"payment_id": payment_a.payment_id})).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(reverse("subscriptions:payment_reconcile", kwargs={"payment_id": payment_a.payment_id})).status_code,
            404,
        )

    # ── Webhooks (Dedicated Webhook Secret + Event Deduplication) ────────────

    def test_webhook_never_substitutes_key_secret_and_deduplicates_events(self):
        payment_a = SubscriptionPayment.objects.create(
            library=self.library_a,
            plan=self.pro_plan,
            amount=self.pro_plan.price,
            gateway_order_id="order_wh_1",
            status=SubscriptionPayment.STATUS_PENDING,
        )
        payload = json.dumps({
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_wh_1",
                        "order_id": "order_wh_1",
                        "status": "captured",
                        "amount": 99900,
                        "currency": "INR",
                    }
                }
            },
        }).encode("utf-8")

        # Signing with key_secret MUST fail
        bad_sig = hmac.new(b"test_platform_secret_value", payload, hashlib.sha256).hexdigest()
        self.assertFalse(verify_razorpay_webhook_signature(payload, bad_sig, "whsec_test_platform_only"))
        wh_url = reverse("subscriptions:razorpay_webhook")
        bad_resp = self.client.post(wh_url, data=payload, content_type="application/json", HTTP_X_RAZORPAY_SIGNATURE=bad_sig)
        self.assertEqual(bad_resp.status_code, 400)

        # Valid webhook signature activates subscription once and ignores duplicate event ID
        good_sig = hmac.new(b"whsec_test_platform_only", payload, hashlib.sha256).hexdigest()
        ok_resp = self.client.post(
            wh_url,
            data=payload,
            content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE=good_sig,
            HTTP_X_RAZORPAY_EVENT_ID="evt_unique_1",
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.sub_a.refresh_from_db()
        self.assertEqual(self.sub_a.plan, self.pro_plan)

        # Replay with same event ID
        replay_resp = self.client.post(
            wh_url,
            data=payload,
            content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE=good_sig,
            HTTP_X_RAZORPAY_EVENT_ID="evt_unique_1",
        )
        self.assertEqual(replay_resp.status_code, 200)
        self.assertEqual(BillingTransaction.objects.filter(library=self.library_a).count(), 1)

    # ── Fine Payments (Admin + Portal) & Self-Registration Verification ──────

    @patch("razorpay.Client")
    def test_finance_admin_fine_order_verify_and_tenant_isolation(self, mock_client_cls):
        member_user_a, member_a, fine_a = self._create_member_and_fine(self.library_a, self.admin_a, "a", Decimal("75.00"))
        _, _, fine_b = self._create_member_and_fine(self.library_b, self.admin_b, "b", Decimal("50.00"))
        mock_client_cls.return_value = _make_fake_client(order_id="order_fine_a", payment_id="pay_fine_a", amount_paise=7500)

        # Finance process_payment renders Test Mode online payment button
        pp_resp = self.client.get(reverse("finance:process_payment") + f"?fine_id={fine_a.fine_id}")
        self.assertEqual(pp_resp.status_code, 200)
        self.assertIn("Pay Online with Razorpay (Test Mode)", pp_resp.content.decode("utf-8"))

        # Admin A creates fine order & verifies
        order_resp = self.client.post(reverse("finance:create_online_order"), {"fine_id": fine_a.fine_id})
        self.assertEqual(order_resp.status_code, 200)
        self.assertEqual(order_resp.json()["amount"], 7500)

        # Cannot create order for Library B fine
        self.assertEqual(self.client.post(reverse("finance:create_online_order"), {"fine_id": fine_b.fine_id}).status_code, 404)

        success_resp = self.client.post(
            reverse("finance:payment_success"),
            {
                "fine_id": fine_a.fine_id,
                "razorpay_order_id": "order_fine_a",
                "razorpay_payment_id": "pay_fine_a",
                "razorpay_signature": "sig_fine",
            },
        )
        self.assertEqual(success_resp.status_code, 302)
        fine_a.refresh_from_db()
        self.assertEqual(fine_a.status, Fine.STATUS_PAID)
        self.assertEqual(FinePayment.objects.filter(fine=fine_a, status=FinePayment.STATUS_SUCCESS).count(), 1)

        # Member A cannot trigger order for Fine B on portal
        self.client.force_login(member_user_a)
        foreign_fine_resp = self.client.post(reverse("portal:create_fine_order"), {"fine_id": fine_b.fine_id})
        self.assertIn(foreign_fine_resp.status_code, (403, 404))

    @patch("razorpay.Client")
    def test_self_registration_rejects_uncaptured_payment_and_accepts_captured(self, mock_client_cls):
        reg = MemberRegistrationRequest.objects.create(
            library=self.library_a,
            first_name="Self",
            last_name="Applicant",
            date_of_birth=date(2000, 1, 1),
            email="selfapp@example.com",
            phone="9876543219",
            fee_amount=Decimal("200.00"),
            gateway_order_id="order_selfreg_1",
            status=MemberRegistrationRequest.STATUS_PENDING_PAYMENT,
        )
        verify_url = reverse("portal:member_self_register_razorpay_verify", args=[reg.request_code])

        # Uncaptured / authorized without capture -> rejected!
        mock_client_cls.return_value = _make_fake_client(
            order_id="order_selfreg_1",
            payment_id="pay_selfreg_1",
            payment_status="failed",
            order_status="created",
            amount_paise=20000,
        )
        self.client.logout()
        fail_resp = self.client.post(verify_url, {
            "token": reg.access_token,
            "razorpay_order_id": "order_selfreg_1",
            "razorpay_payment_id": "pay_selfreg_1",
            "razorpay_signature": "sig_selfreg",
        })
        self.assertEqual(fail_resp.status_code, 302)
        reg.refresh_from_db()
        self.assertEqual(reg.payment_status, MemberRegistrationRequest.PAY_PENDING)

        # Captured & paid -> accepted!
        mock_client_cls.return_value = _make_fake_client(
            order_id="order_selfreg_1",
            payment_id="pay_selfreg_1",
            payment_status="captured",
            order_status="paid",
            amount_paise=20000,
        )
        ok_resp = self.client.post(verify_url, {
            "token": reg.access_token,
            "razorpay_order_id": "order_selfreg_1",
            "razorpay_payment_id": "pay_selfreg_1",
            "razorpay_signature": "sig_selfreg",
        })
        self.assertEqual(ok_resp.status_code, 302)
        reg.refresh_from_db()
        self.assertEqual(reg.payment_status, MemberRegistrationRequest.PAY_PAID)
