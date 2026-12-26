from datetime import date, timedelta
from decimal import Decimal
import hashlib
import hmac
import json
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from accounts.models import Library
from finance.models import Fine, Payment as FinePayment
from finance.razorpay_config import RazorpayCredentials, get_razorpay_credentials
from finance.razorpay_service import (
    RazorpayVerificationError,
    amount_to_paise,
    create_fine_order,
    verify_and_capture_payment,
)
from finance.razorpay_webhooks import process_razorpay_event
from subscriptions.models import Payment as SubscriptionPayment, Plan, Subscription


class RazorpayConfigurationTests(SimpleTestCase):
    @override_settings(RAZORPAY_KEY_ID="rzp_test_example", RAZORPAY_KEY_SECRET="secret", RAZORPAY_WEBHOOK_SECRET="")
    def test_environment_test_keys_are_accepted_without_a_webhook_secret(self):
        credentials = get_razorpay_credentials()
        self.assertTrue(credentials.is_test_mode)
        self.assertTrue(credentials.is_configured())
        self.assertFalse(credentials.webhook_secret)

    @override_settings(RAZORPAY_KEY_ID="rzp_live_example", RAZORPAY_KEY_SECRET="secret")
    def test_live_keys_are_rejected_in_test_only_mode(self):
        self.assertFalse(get_razorpay_credentials().is_configured())

    def test_rupees_convert_to_paise_without_float_rounding(self):
        self.assertEqual(amount_to_paise(Decimal("123.45")), 12345)


class RazorpayVerificationTests(SimpleTestCase):
    def _client(self, payment_status="captured"):
        client = Mock()
        client.payment.fetch.return_value = {
            "id": "pay_test_1", "order_id": "order_test_1", "amount": 12345,
            "currency": "INR", "status": payment_status,
        }
        client.order.fetch.return_value = {
            "id": "order_test_1", "amount_paid": 12345,
            "currency": "INR", "status": "paid",
        }
        return client

    def test_authorized_payment_is_captured_before_acceptance(self):
        client = self._client(payment_status="authorized")
        client.payment.fetch.side_effect = [
            {"id": "pay_test_1", "order_id": "order_test_1", "amount": 12345, "currency": "INR", "status": "authorized"},
            {"id": "pay_test_1", "order_id": "order_test_1", "amount": 12345, "currency": "INR", "status": "captured"},
        ]
        verify_and_capture_payment(
            client, order_id="order_test_1", payment_id="pay_test_1",
            signature="signed", amount=Decimal("123.45"),
        )
        client.utility.verify_payment_signature.assert_called_once()
        client.payment.capture.assert_called_once_with("pay_test_1", 12345)

    def test_bad_signature_is_rejected_without_capture(self):
        client = self._client(payment_status="authorized")
        client.utility.verify_payment_signature.side_effect = ValueError("bad signature")
        with self.assertRaises(RazorpayVerificationError):
            verify_and_capture_payment(
                client, order_id="order_test_1", payment_id="pay_test_1",
                signature="invalid", amount=Decimal("123.45"),
            )
        client.payment.capture.assert_not_called()

    def test_authorized_but_not_captured_payment_is_not_accepted(self):
        client = self._client(payment_status="authorized")
        with self.assertRaises(RazorpayVerificationError):
            verify_and_capture_payment(
                client, order_id="order_test_1", payment_id="pay_test_1",
                signature="signed", amount=Decimal("123.45"),
            )


class RazorpayDatabaseFlowTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user("rzp_library", password="test-pass")
        self.library = Library.objects.create(
            user=self.user, library_name="Razorpay Test Library", institute_type="Institution",
            institute_email="rzp-library@example.test", address="Main Road",
        )
        self.free_plan = Plan.objects.create(
            name="Free", slug="rzp-free", tier=Plan.TIER_FREE, is_free=True,
            is_active=True, is_draft=False, duration_days=365,
        )
        self.paid_plan = Plan.objects.create(
            name="Test Plus", slug="rzp-plus", tier=Plan.TIER_BASIC,
            price=Decimal("123.45"), billing_cycle=Plan.BILLING_MONTHLY,
            duration_days=30, is_active=True, is_draft=False,
        )
        self.subscription = Subscription.objects.create(
            library=self.library, plan=self.free_plan, status=Subscription.STATUS_ACTIVE,
            start_date=date.today(), expiry_date=date.today() + timedelta(days=3650),
        )

    @override_settings(RAZORPAY_KEY_ID="rzp_test_example", RAZORPAY_KEY_SECRET="secret")
    @patch("razorpay.Client")
    def test_subscription_checkout_and_verified_callback_activate_plan(self, client_factory):
        gateway = client_factory.return_value
        gateway.order.create.return_value = {"id": "order_sub_test"}
        gateway.payment.fetch.return_value = {
            "id": "pay_sub_test", "order_id": "order_sub_test", "amount": 12345,
            "currency": "INR", "status": "captured",
        }
        gateway.order.fetch.return_value = {
            "id": "order_sub_test", "status": "paid", "amount_paid": 12345, "currency": "INR",
        }
        self.client.force_login(self.user)

        started = self.client.post(reverse("subscriptions:checkout", args=[self.paid_plan.slug]), secure=True)
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.json()["order_id"], "order_sub_test")
        self.assertEqual(started.json()["amount"], 12345)
        payment = SubscriptionPayment.objects.get(library=self.library)

        verified = self.client.post(reverse("subscriptions:payment_verify", args=[payment.payment_id]), {
            "razorpay_order_id": "order_sub_test",
            "razorpay_payment_id": "pay_sub_test",
            "razorpay_signature": "valid-signature",
        }, secure=True)
        self.assertEqual(verified.status_code, 200)
        payment.refresh_from_db()
        self.subscription.refresh_from_db()
        self.assertEqual(payment.status, SubscriptionPayment.STATUS_SUCCESS)
        self.assertEqual(payment.gateway_payment_id, "pay_sub_test")
        self.assertEqual(self.subscription.plan_id, self.paid_plan.pk)
        self.assertEqual(self.subscription.expiry_date, date.today() + timedelta(days=30))

        duplicate = self.client.post(reverse("subscriptions:payment_verify", args=[payment.payment_id]), {
            "razorpay_order_id": "order_sub_test",
            "razorpay_payment_id": "pay_sub_test",
            "razorpay_signature": "valid-signature",
        }, secure=True)
        self.assertEqual(duplicate.status_code, 200)
        self.subscription.refresh_from_db()
        self.assertEqual(self.subscription.renewal_count, 1)

    @override_settings(RAZORPAY_KEY_ID="rzp_test_example", RAZORPAY_KEY_SECRET="secret")
    @patch("razorpay.Client")
    def test_fine_checkout_success_verifies_and_records_gateway_payment(self, client_factory):
        fine = Fine.objects.create(library=self.library, amount=Decimal("50.00"))
        payment = FinePayment.objects.create(
            library=self.library, fine=fine, amount=fine.amount, method=FinePayment.METHOD_ONLINE,
            status=FinePayment.STATUS_PENDING, gateway_order_id="order_fine_callback", receipt_number="RCT-FINE-TEST",
        )
        gateway = client_factory.return_value
        gateway.payment.fetch.return_value = {
            "id": "pay_fine_callback", "order_id": "order_fine_callback", "amount": 5000,
            "currency": "INR", "status": "captured",
        }
        gateway.order.fetch.return_value = {
            "id": "order_fine_callback", "status": "paid", "amount_paid": 5000, "currency": "INR",
        }
        self.client.force_login(self.user)
        data = {
            "fine_id": fine.fine_id,
            "razorpay_order_id": "order_fine_callback",
            "razorpay_payment_id": "pay_fine_callback",
            "razorpay_signature": "valid-signature",
        }
        response = self.client.post(reverse("finance:payment_success"), data, secure=True)
        self.assertEqual(response.status_code, 302)
        payment.refresh_from_db()
        fine.refresh_from_db()
        self.assertEqual(payment.status, FinePayment.STATUS_SUCCESS)
        self.assertEqual(payment.gateway_payment_id, "pay_fine_callback")
        self.assertEqual(fine.status, Fine.STATUS_PAID)

        duplicate = self.client.post(reverse("finance:payment_success"), data, secure=True)
        self.assertEqual(duplicate.status_code, 302)
        payment.refresh_from_db()
        self.assertEqual(payment.status, FinePayment.STATUS_SUCCESS)

    def test_webhook_captured_fine_marks_fine_paid_once_and_is_tenant_scoped(self):
        fine = Fine.objects.create(library=self.library, amount=Decimal("50.00"))
        payment = FinePayment.objects.create(
            library=self.library, fine=fine, amount=fine.amount, method=FinePayment.METHOD_ONLINE,
            status=FinePayment.STATUS_PENDING, gateway_order_id="order_fine_test", receipt_number="RCT-TEST",
        )
        event = {
            "payload": {"payment": {"entity": {
                "id": "pay_fine_test", "order_id": "order_fine_test", "amount": 5000,
                "currency": "INR", "status": "captured",
            }}}
        }
        self.assertTrue(process_razorpay_event(self.library, "payment.captured", event))
        self.assertTrue(process_razorpay_event(self.library, "payment.captured", event))
        payment.refresh_from_db()
        fine.refresh_from_db()
        self.assertEqual(payment.status, FinePayment.STATUS_SUCCESS)
        self.assertEqual(payment.gateway_payment_id, "pay_fine_test")
        self.assertEqual(fine.status, Fine.STATUS_PAID)

        other_user = get_user_model().objects.create_user("other_rzp_library", password="test-pass")
        other_library = Library.objects.create(
            user=other_user, library_name="Other Razorpay Library", institute_type="Institution",
            institute_email="other-rzp@example.test", address="Other Road",
        )
        self.assertFalse(process_razorpay_event(other_library, "payment.captured", event))

    def test_authorized_or_failed_attempt_does_not_activate_or_close_subscription_order(self):
        payment = SubscriptionPayment.objects.create(
            library=self.library, plan=self.paid_plan, amount=self.paid_plan.price,
            payment_method=SubscriptionPayment.METHOD_RAZORPAY, status=SubscriptionPayment.STATUS_PENDING,
            gateway_order_id="order_sub_event",
        )
        entity = {"id": "pay_sub_event", "order_id": "order_sub_event", "amount": 12345, "currency": "INR"}
        process_razorpay_event(self.library, "payment.authorized", {"payload": {"payment": {"entity": {**entity, "status": "authorized"}}}})
        payment.refresh_from_db()
        self.assertEqual(payment.status, SubscriptionPayment.STATUS_PENDING)
        process_razorpay_event(self.library, "payment.failed", {"payload": {"payment": {"entity": {**entity, "status": "failed"}}}})
        payment.refresh_from_db()
        self.subscription.refresh_from_db()
        self.assertEqual(payment.status, SubscriptionPayment.STATUS_PENDING)
        self.assertEqual(payment.gateway_payment_id, "pay_sub_event")
        self.assertEqual(self.subscription.plan_id, self.free_plan.pk)

    @patch("razorpay.Client")
    def test_fine_order_creation_reuses_pending_order_and_ignores_client_amount(self, client_factory):
        fine = Fine.objects.create(library=self.library, amount=Decimal("75.25"))
        credentials = RazorpayCredentials("rzp_test_example", "secret", source="environment")
        gateway = client_factory.return_value
        gateway.order.create.return_value = {"id": "order_fine_once"}
        first = create_fine_order(library=self.library, fine=fine, collected_by="Member", credentials=credentials)
        second = create_fine_order(library=self.library, fine=fine, collected_by="Member", credentials=credentials)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(first.amount, Decimal("75.25"))
        gateway.order.create.assert_called_once()


class RazorpayMissingCredentialsViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("no_rzp", password="test-pass")
        self.library = Library.objects.create(
            user=self.user, library_name="No Keys Library", institute_type="Institution",
            institute_email="no-rzp@example.test", address="Main Road",
        )
        self.plan = Plan.objects.create(
            name="No Keys Plan", slug="no-keys", tier=Plan.TIER_BASIC, price=Decimal("10.00"),
            duration_days=30, is_active=True, is_draft=False,
        )

    @override_settings(RAZORPAY_KEY_ID="", RAZORPAY_KEY_SECRET="")
    def test_subscription_order_is_rejected_without_credentials(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("subscriptions:checkout", args=[self.plan.slug]), secure=True)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(SubscriptionPayment.objects.exists())


class RazorpayWebhookViewTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("webhook_library", password="test-pass")
        self.library = Library.objects.create(
            user=user, library_name="Webhook Library", institute_type="Institution",
            institute_email="webhook@example.test", address="Main Road",
        )

    @override_settings(
        RAZORPAY_KEY_ID="rzp_test_webhook", RAZORPAY_KEY_SECRET="api-secret",
        RAZORPAY_WEBHOOK_SECRET="webhook-secret",
    )
    def test_webhook_checks_raw_body_signature(self):
        body = json.dumps({"event": "unknown.event", "payload": {}}).encode()
        signature = hmac.new(b"webhook-secret", body, hashlib.sha256).hexdigest()
        url = reverse("finance:razorpay_webhook", args=[self.library.pk])
        accepted = self.client.post(
            url, data=body, content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE=signature,
            secure=True,
        )
        rejected = self.client.post(
            url, data=body, content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE="wrong-signature",
            secure=True,
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(rejected.status_code, 400)

    @override_settings(RAZORPAY_KEY_ID="rzp_test_webhook", RAZORPAY_KEY_SECRET="api-secret", RAZORPAY_WEBHOOK_SECRET="")
    def test_webhook_secret_is_required_and_never_uses_api_secret(self):
        response = self.client.post(
            reverse("finance:razorpay_webhook", args=[self.library.pk]),
            data=b"{}", content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE="anything",
            secure=True,
        )
        self.assertEqual(response.status_code, 403)
