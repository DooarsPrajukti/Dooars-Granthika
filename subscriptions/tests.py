from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from accounts.models import Library
from members.models import Member
from subscriptions.features import (
    check_library_quota,
    company_plans_configured,
    library_has_active_subscription,
    library_has_feature,
)
from subscriptions.models import Plan, Subscription


class CompanyPlanGatingTests(TestCase):
    def setUp(self):
        self.inst_user = User.objects.create_user(
            username="lib_inst", email="inst@example.com", password="!"
        )
        self.inst_lib = Library.objects.create(
            user=self.inst_user,
            library_name="Inst Library",
            institute_type="Institution",
            institute_email="inst@example.com",
            address="Main Road",
        )
        self.rural_user = User.objects.create_user(
            username="lib_rural", email="rural@example.com", password="!"
        )
        self.rural_lib = Library.objects.create(
            user=self.rural_user,
            library_name="Rural Library",
            institute_type="government_rural",
            institute_email="rural@example.com",
            address="Village Square",
        )

    def test_unrestricted_access_when_no_company_plans_exist(self):
        self.assertFalse(company_plans_configured())
        self.assertTrue(library_has_active_subscription(self.inst_lib))
        self.assertTrue(library_has_active_subscription(self.rural_lib))

        for feat in (
            "student_portal",
            "teacher_portal",
            "advance_booking",
            "reports",
            "export",
            "sms",
            "email_reminders",
            "custom_branding",
            "api_access",
        ):
            self.assertTrue(library_has_feature(self.inst_lib, feat), feat)
        self.assertTrue(library_has_feature(self.rural_lib, "member_portal"))

        ok_m, _ = check_library_quota(self.inst_lib, "members", 100)
        ok_b, _ = check_library_quota(self.inst_lib, "books", 5000)
        self.assertTrue(ok_m)
        self.assertTrue(ok_b)

        self.client.force_login(self.inst_user)
        resp_rep = self.client.get(reverse("reports:overview"))
        self.assertEqual(resp_rep.status_code, 200)
        resp_exp = self.client.get(reverse("reports:export_books"))
        self.assertEqual(resp_exp.status_code, 200)

    def test_strict_per_library_plan_gating_once_company_plans_exist(self):
        basic = Plan.objects.create(
            name="Basic",
            slug="basic",
            tier=Plan.TIER_BASIC,
            price=Decimal("499.00"),
            max_members=1,
            max_books=10,
            max_book_copies=20,
            allow_reports=True,
            allow_export=False,
            allow_student_portal=False,
            allow_advance_booking=False,
        )
        pro = Plan.objects.create(
            name="Pro",
            slug="pro",
            tier=Plan.TIER_PRO,
            price=Decimal("1499.00"),
            max_members=500,
            max_books=2000,
            max_book_copies=5000,
            allow_reports=True,
            allow_export=True,
            allow_student_portal=True,
            allow_teacher_portal=True,
            allow_advance_booking=True,
            allow_custom_branding=True,
        )
        self.assertTrue(company_plans_configured())

        # Assign Basic to inst_lib and Pro to rural_lib (or upgrade inst_lib later)
        Subscription.objects.create(
            library=self.inst_lib,
            plan=basic,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )
        self.assertTrue(library_has_feature(self.inst_lib, "reports"))
        self.assertFalse(library_has_feature(self.inst_lib, "export"))
        self.assertFalse(library_has_feature(self.inst_lib, "student_portal"))

        self.client.force_login(self.inst_user)
        resp_exp_blocked = self.client.get(reverse("reports:export_books"))
        self.assertEqual(resp_exp_blocked.status_code, 302)
        self.assertIn("/subscriptions/plans/", resp_exp_blocked.url)

        # Member quota enforced on Basic (max_members=1)
        Member.objects.create(
            owner=self.inst_user,
            first_name="A",
            last_name="One",
            email="a1@example.com",
            phone="9876543210",
            date_of_birth=date(2004, 1, 15),
            role="student",
        )
        ok_m2, err_m2 = check_library_quota(self.inst_lib, "members", 1)
        self.assertFalse(ok_m2)
        self.assertIn("Member limit reached", err_m2)

        # Upgrade inst_lib to Pro -> Pro features & limits unlocked
        sub = self.inst_lib.subscription_detail
        sub.activate(pro)
        self.assertTrue(library_has_feature(self.inst_lib, "export"))
        self.assertTrue(library_has_feature(self.inst_lib, "student_portal"))
        ok_m2_pro, _ = check_library_quota(self.inst_lib, "members", 1)
        self.assertTrue(ok_m2_pro)
        resp_exp_ok = self.client.get(reverse("reports:export_books"))
        self.assertEqual(resp_exp_ok.status_code, 200)
