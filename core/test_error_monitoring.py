"""Verification tests for Centralized Error Handling, Sanitized Logging, and Superuser Error Monitor."""

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.db import IntegrityError
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from accounts.models import Library
from core.error_monitoring import log_system_error, sanitize_text, sanitize_value
from core.models import SystemErrorLog


class CentralizedErrorMonitoringTests(TestCase):
    def setUp(self):
        cache.clear()
        self.superuser = User.objects.create_superuser(
            username="err_super", email="super_alerts@example.com", password="pw"
        )
        self.admin_user = User.objects.create_user(
            username="err_lib_admin", email="lib_admin@example.com", password="pw"
        )
        self.library = Library.objects.create(
            user=self.admin_user,
            library_name="Monitoring Test Library",
            institute_type="Institution",
            institute_email="lib_admin@example.com",
            address="1 Test Road",
        )

    def test_sensitive_values_are_redacted(self):
        payload = sanitize_value({
            "username": "ashim",
            "password": "SuperSecretPassword!",
            "otp": "482910",
            "razorpay_signature": "sig_123456",
            "nested": {"api_key": "rzp_test_abcdef123456"},
        })
        self.assertEqual(payload["username"], "ashim")
        self.assertEqual(payload["password"], "[REDACTED]")
        self.assertEqual(payload["otp"], "[REDACTED]")
        self.assertEqual(payload["razorpay_signature"], "[REDACTED]")
        self.assertEqual(payload["nested"]["api_key"], "[REDACTED]")
        self.assertIn("[REDACTED_KEY]", sanitize_text("Failed using key rzp_test_9999999999"))

    @override_settings(DEBUG=False, ALLOWED_HOSTS=["testserver", "localhost"])
    def test_404_and_api_json_error_responses_are_logged_and_sanitized(self):
        resp_html = self.client.get("/non-existent-admin-route-xyz/")
        self.assertEqual(resp_html.status_code, 404)
        self.assertTrue(resp_html.has_header("X-Request-ID"))
        self.assertTrue(resp_html.has_header("X-Correlation-ID"))
        self.assertIn("Page Not Found", resp_html.content.decode("utf-8"))

        resp_api = self.client.get("/api/v1/does-not-exist/", HTTP_ACCEPT="application/json")
        self.assertEqual(resp_api.status_code, 404)
        data = resp_api.json()
        self.assertEqual(data["status_code"], 404)
        self.assertTrue(data["error_id"].startswith("ERR-"))

        self.assertTrue(SystemErrorLog.objects.filter(url__contains="/non-existent-admin-route-xyz/").exists())
        self.assertTrue(SystemErrorLog.objects.filter(url__contains="/api/v1/does-not-exist/").exists())

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_critical_error_throttles_duplicate_superuser_notifications(self):
        factory = RequestFactory()
        req = factory.post("/finance/order/?password=hidden", {"token": "abc"})
        req.user = self.admin_user
        req.request_id = "req-111"
        req.correlation_id = "corr-111"

        e1 = log_system_error(request=req, exc=IntegrityError("duplicate row"), status_code=500, module="finance")
        e2 = log_system_error(request=req, exc=IntegrityError("duplicate row"), status_code=500, module="finance")
        self.assertIsNotNone(e1)
        self.assertIsNotNone(e2)
        self.assertEqual(e1.severity, SystemErrorLog.SEVERITY_CRITICAL)
        self.assertEqual(e1.library_id, self.library.pk)
        self.assertEqual(e1.request_meta["query_params"]["password"], "[REDACTED]")
        self.assertIn("[REDACTED_FIELD]", e1.request_meta["post_keys"])
        # Duplicate email alert within cooldown must be throttled to 1 email
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("super_alerts@example.com", mail.outbox[0].to)

    def test_superuser_only_error_monitoring_dashboard_and_resolution(self):
        err = log_system_error(status_code=500, module="books", message="Book failure")
        list_url = reverse("superuser:error_monitoring_list")
        detail_url = reverse("superuser:error_monitoring_detail", args=[err.pk])

        # Library admin cannot access superuser error monitor
        self.client.force_login(self.admin_user)
        blocked = self.client.get(list_url)
        self.assertIn(blocked.status_code, (302, 403))

        # Superuser can view, filter, and resolve
        self.client.force_login(self.superuser)
        resp_list = self.client.get(list_url, {"code": "5xx", "severity": "critical"})
        self.assertEqual(resp_list.status_code, 200)
        self.assertContains(resp_list, err.error_id)

        resp_detail = self.client.get(detail_url)
        self.assertEqual(resp_detail.status_code, 200)
        self.assertContains(resp_detail, "Book failure")

        resp_post = self.client.post(
            detail_url,
            {"status": SystemErrorLog.STATUS_RESOLVED, "resolution_notes": "Root cause patched"},
        )
        self.assertEqual(resp_post.status_code, 302)
        err.refresh_from_db()
        self.assertEqual(err.status, SystemErrorLog.STATUS_RESOLVED)
        self.assertEqual(err.resolution_notes, "Root cause patched")
        self.assertEqual(err.resolved_by_id, self.superuser.pk)
