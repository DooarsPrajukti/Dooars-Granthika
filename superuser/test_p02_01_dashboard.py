import json
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import Library, Subscription as AccSubscription
from books.models import Book, BookCopy
from members.models import Member
from subscriptions.models import Plan, Subscription
from superuser.models import BillingTransaction, StaffMember, StaffRole

User = get_user_model()


@override_settings(SECURE_SSL_REDIRECT=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class SuperAdminDashboardP0201Tests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()

        self.su = User.objects.create_superuser(
            username="DPDG990001", email="su@example.com", password=None
        )
        self.lib_owner = User.objects.create_user(
            username="DGALPAD12260001", email="lib@example.com", password=None
        )
        self.lib = Library.objects.create(
            user=self.lib_owner,
            library_name="Dooars Central Library",
            institute_name="Dooars Institute",
            institute_type="public_library",
            institute_email="lib@example.com",
            address="Main Road",
            district="Alipurduar",
            state="West Bengal",
            country="India",
        )
        # Paid active plan + legacy AccSub sync
        self.pro_plan = Plan.objects.create(
            name="Pro",
            slug="pro",
            tier=Plan.TIER_PRO,
            price=Decimal("999.00"),
            is_active=True,
            is_draft=False,
            is_free=False,
            max_members=100,
            max_books=1000,
            max_book_copies=2000,
        )
        Subscription.objects.create(
            library=self.lib,
            plan=self.pro_plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=4),
        )
        AccSubscription.objects.filter(library=self.lib).update(
            plan="pro",
            is_active=True,
            expiry_date=date.today() + timedelta(days=4),
        )
        Member.objects.create(
            owner=self.lib_owner,
            role="general",
            first_name="Asha",
            last_name="Sen",
            email="asha@example.com",
            phone="9876543210",
            date_of_birth=date(1999, 3, 10),
            status="active",
        )
        book = Book.objects.create(
            owner=self.lib_owner, title="Clean Architecture", author="Robert C. Martin"
        )
        BookCopy.objects.create(book=book, copy_id="DGALPBK1226001", status="available")

        BillingTransaction.objects.create(
            library=self.lib,
            accounts_subscription=self.lib.subscription,
            library_name=self.lib.library_name,
            amount=Decimal("999.00"),
            type=BillingTransaction.TYPE_INITIAL,
            status=BillingTransaction.STATUS_PAID,
        )

    def test_dashboard_blocks_anonymous_and_library_admin_users(self):
        # Anonymous visitor must redirect to superuser login
        anon_resp = self.client.get(reverse("superuser:dashboard"))
        self.assertEqual(anon_resp.status_code, 302)
        self.assertIn(reverse("superuser:login"), anon_resp["Location"])

        # Authenticated Library Admin (non-company user) must be blocked
        self.client.force_login(self.lib_owner)
        lib_resp = self.client.get(reverse("superuser:dashboard"))
        self.assertRedirects(lib_resp, reverse("home"), fetch_redirect_response=False)

    def test_superuser_dashboard_renders_real_kpis_charts_and_tables(self):
        self.client.force_login(self.su)
        resp = self.client.get(reverse("superuser:dashboard"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        # Real KPI values
        self.assertEqual(resp.context["total_libraries"], 1)
        self.assertEqual(resp.context["active_libraries"], 1)
        self.assertEqual(resp.context["inactive_libraries"], 0)
        self.assertEqual(resp.context["pending_setup_libraries"], 1)
        self.assertEqual(resp.context["total_members"], "1")
        self.assertEqual(resp.context["total_books"], "1")
        self.assertEqual(resp.context["active_subs"], 1)
        self.assertEqual(resp.context["trial_subs"], 0)
        self.assertEqual(resp.context["mrr"], "999.00")
        self.assertEqual(resp.context["platform_revenue"], "999.00")
        self.assertEqual(resp.context["paid_tx_count"], 1)
        self.assertEqual(resp.context["failed_tx_count"], 0)

        # Valid JSON chart payloads
        rev_labels = json.loads(resp.context["revenue_labels_json"])
        rev_values = json.loads(resp.context["revenue_values_json"])
        growth_labels = json.loads(resp.context["growth_labels_json"])
        growth_values = json.loads(resp.context["growth_values_json"])
        plan_labels = json.loads(resp.context["plan_labels_json"])
        plan_values = json.loads(resp.context["plan_values_json"])
        self.assertEqual(len(rev_labels), 12)
        self.assertEqual(rev_values[-1], 999.0)
        self.assertEqual(len(growth_labels), 12)
        self.assertEqual(growth_values[-1], 1)
        self.assertEqual(plan_labels, ["Pro"])
        self.assertEqual(plan_values, [1])

        # Key sections & action links exist
        self.assertIn("Dooars Central Library", html)
        self.assertIn("Recent Institutions", html)
        self.assertIn("Institution Growth", html)
        self.assertIn("Recent Platform Activities", html)
        self.assertIn("Expiring Soon", html)
        self.assertIn("Recent Transactions", html)
        self.assertIn(reverse("superuser:branding_cms"), html)
        self.assertIn(reverse("superuser:staff_add"), html)
        self.assertIn(reverse("superuser:revenue_report"), html)
        self.assertIn(reverse("superuser:plan_create"), html)

    def test_staff_dashboard_scoping_and_notifications_feed(self):
        role = StaffRole.objects.create(
            name="Library Operations",
            slug="lib-ops",
            department="support",
            level=4,
            permissions={"can_view_libraries": True},
            is_active=True,
        )
        staff_user = User.objects.create_user(
            username="DPDG990002",
            email="ops@example.com",
            first_name="Ops",
            last_name="Staff",
        )
        staff_member = StaffMember.objects.create(
            user=staff_user,
            employee_id="DPDG990002",
            primary_role=role,
            can_access_portal=True,
            status=StaffMember.STATUS_ACTIVE,
        )

        self.client.force_login(staff_user)
        resp = self.client.get(reverse("superuser:dashboard"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        # Has library access only
        self.assertIn("Recent Institutions", html)
        self.assertIn("Dooars Central Library", html)
        # Must NOT leak billing, MRR, or subscription plans
        self.assertNotIn("Recent Transactions", html)
        self.assertNotIn("Subscriptions by Plan", html)
        self.assertNotIn("Platform Revenue &amp; MRR", html)

        # Notifications API returns recent library alert only (no billing/sub alerts)
        notif_resp = self.client.get(reverse("superuser:notifications_feed"))
        self.assertEqual(notif_resp.status_code, 200)
        payload = notif_resp.json()
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["items"][0]["title"], "New library registered")

        # Disabling portal access immediately blocks dashboard access
        staff_member.can_access_portal = False
        staff_member.save(update_fields=["can_access_portal"])
        blocked_resp = self.client.get(reverse("superuser:dashboard"))
        self.assertRedirects(blocked_resp, reverse("superuser:staff_login"), fetch_redirect_response=False)

    def test_plan_create_shows_visible_errors_confirmation_toast_and_notification(self):
        from django.test import override_settings
        from subscriptions.models import Plan

        self.client.force_login(self.su)

        # Missing required confirmation/fields must show visible error banner + toast
        bad_resp = self.client.post(
            reverse("superuser:plan_create"),
            data={
                "plan_action": "publish",
                "name": "Silver Plan",
                "slug": "silver-plan",
                "price": "199.00",
                "billing_cycle": "monthly",
                "duration_days": "30",
            },
            secure=True,
        )
        self.assertEqual(bad_resp.status_code, 200)
        bad_html = bad_resp.content.decode("utf-8")
        self.assertIn("Plan could not be created", bad_html)
        self.assertIn("Please fix the following before saving or publishing", bad_html)

        # Valid publish saves plan, redirects to plans_list with success alert + toast + bell notification
        ok_resp = self.client.post(
            reverse("superuser:plan_create"),
            data={
                "plan_action": "publish",
                "name": "Silver Plan",
                "slug": "silver-plan",
                "price": "199.00",
                "billing_cycle": "monthly",
                "duration_days": "30",
                "max_members": "100",
                "max_books": "500",
                "max_book_copies": "1000",
                "confirm_publish": "on",
                "confirm_entitlement_change": "on",
            },
            follow=True,
            secure=True,
        )
        self.assertEqual(ok_resp.status_code, 200)
        ok_html = ok_resp.content.decode("utf-8")
        self.assertTrue(Plan.objects.filter(slug="silver-plan", is_active=True, is_draft=False).exists())
        self.assertIn("created and published", ok_html)
        self.assertIn('data-toast-message=', ok_html)

        notif_resp = self.client.get(reverse("superuser:notifications_feed"), secure=True)
        self.assertEqual(notif_resp.status_code, 200)
        titles = [item["title"] for item in notif_resp.json()["items"]]
        self.assertIn("Subscription plan created", titles)
