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
    get_active_plan,
    library_has_active_subscription,
    library_has_feature,
)
from subscriptions.models import Plan, Subscription
from subscriptions.models import CommonFeature, Feature, FeatureGroup, PlanEntitlement
from superuser.forms import PlanForm


class GranularPlanEntitlementTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="catalog_library", email="catalog@example.com", password="!")
        self.library = Library.objects.create(
            user=self.user,
            library_name="Catalog Library",
            institute_type="Institution",
            institute_email="catalog@example.com",
            address="Main Road",
        )

    def _plan_form_data(self, selected):
        return {
            "name": "Catalog Plan",
            "slug": "enterprise",
            "description": "Individually configured",
            "price": "1000.00",
            "billing_cycle": "monthly",
            "duration_days": "30",
            "max_members": "1",
            "max_books": "20",
            "max_book_copies": "40",
            "plan_action": "publish",
            "confirm_publish": "on",
            "confirm_entitlement_change": "on",
            "selected_features": [str(feature.pk) for feature in selected],
        }

    def test_new_plan_has_no_automatic_feature_assignments(self):
        plan = Plan.objects.create(name="Unassigned", slug="unassigned")
        self.assertTrue(plan.is_draft)
        self.assertFalse(plan.is_active)
        self.assertEqual(plan.tier, "")
        published_custom = Plan(
            name="Regional Library", slug="regional-library", tier="",
            is_active=True, is_draft=False, duration_days=30,
        )
        pro = Plan(name="Pro", slug="pro", tier=Plan.TIER_PRO)
        self.assertTrue(published_custom.is_upgrade_from(pro))
        self.assertIsNone(plan.max_members)
        self.assertIsNone(plan.max_books)
        self.assertIsNone(plan.max_book_copies)
        self.assertFalse(plan.feature_catalog_managed)
        self.assertFalse(plan.feature_entitlements.exists())
        Subscription.objects.create(
            library=self.library,
            plan=plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )
        self.assertIsNone(get_active_plan(self.library))
        subscription = self.library.subscription_detail
        with self.assertRaises(ValueError):
            subscription.activate(plan)

    def test_new_builder_starts_blank_and_unselected(self):
        form = PlanForm()
        for field_name in ("name", "slug", "price", "billing_cycle", "duration_days", "max_members", "max_books", "max_book_copies"):
            self.assertIn(field_name, form.fields)
            self.assertFalse(form[field_name].value())
        self.assertIn(form["selected_features"].value(), (None, []))
        self.assertNotIn("max_staff", form.fields)

    def test_zero_price_requires_explicit_confirmation_even_for_draft(self):
        data = self._plan_form_data([])
        data.update({"price": "0", "plan_action": "draft"})
        data.pop("confirm_zero_price", None)
        form = PlanForm(data=data)
        self.assertFalse(form.is_valid())
        self.assertIn("confirm_zero_price", form.errors)

        data["confirm_zero_price"] = "on"
        confirmed_form = PlanForm(data=data)
        self.assertTrue(confirmed_form.is_valid(), confirmed_form.errors)

    def test_common_features_are_not_selectable_as_plan_specific_features(self):
        feature = Feature.objects.get(key="book_list")
        CommonFeature.objects.create(feature=feature, is_enabled=True)
        form = PlanForm()
        self.assertNotIn(feature, form.fields["selected_features"].queryset)

    def test_incomplete_draft_can_be_reopened_and_saved_without_browser_required_fields(self):
        form = PlanForm(data={"plan_action": "draft"})
        self.assertFalse(any(field.required for field in form.fields.values()))
        self.assertTrue(form.is_valid(), form.errors)
        plan = form.save()
        self.assertTrue(plan.is_draft)
        self.assertFalse(plan.is_active)

    def test_plan_builder_saves_individual_features_and_backend_uses_active_plan(self):
        catalog = {feature.key: feature for feature in Feature.objects.filter(key__in=["book_list", "book_add", "book_delete"])}
        form = PlanForm(data=self._plan_form_data([catalog["book_list"], catalog["book_add"]]))
        self.assertTrue(form.is_valid(), form.errors)
        plan = form.save()
        self.assertTrue(plan.feature_catalog_managed)
        self.assertTrue(PlanEntitlement.objects.get(plan=plan, feature=catalog["book_add"]).is_enabled)
        self.assertFalse(PlanEntitlement.objects.get(plan=plan, feature=catalog["book_delete"]).is_enabled)

        Subscription.objects.create(
            library=self.library,
            plan=plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )
        self.assertTrue(library_has_feature(self.library, "book_add"))
        self.assertFalse(library_has_feature(self.library, "book_delete"))

    def test_blank_custom_plan_saves_as_non_purchasable_draft(self):
        data = self._plan_form_data([])
        for field in ("name", "slug", "price", "billing_cycle", "duration_days"):
            data.pop(field, None)
        data["plan_action"] = "draft"
        form = PlanForm(data=data)
        self.assertTrue(form.is_valid(), form.errors)
        plan = form.save()
        self.assertTrue(plan.is_draft)
        self.assertFalse(plan.is_active)
        self.assertIsNone(plan.price)
        self.assertIsNone(plan.duration_days)
        self.assertEqual(plan.billing_cycle, "")
        self.assertEqual(plan.feature_entitlements.filter(is_enabled=True, feature__feature_type=Feature.TYPE_BOOLEAN).count(), 0)

    def test_plan_builder_requires_dependencies_to_be_selected_manually(self):
        book_add = Feature.objects.get(key="book_add")
        data = self._plan_form_data([book_add])
        data["plan_action"] = "publish"
        form = PlanForm(data=data)
        self.assertFalse(form.is_valid())
        self.assertIn("requires", str(form.errors).lower())

    def test_plan_builder_rejects_circular_feature_dependencies(self):
        group = FeatureGroup.objects.create(key="test_cycle", name="Test Cycle")
        first = Feature.objects.create(
            key="test_cycle_first", name="Cycle First", group=group,
            description="First test capability", implementation_status=Feature.STATUS_IMPLEMENTED,
        )
        second = Feature.objects.create(
            key="test_cycle_second", name="Cycle Second", group=group,
            description="Second test capability", implementation_status=Feature.STATUS_IMPLEMENTED,
        )
        first.dependencies.add(second)
        second.dependencies.add(first)
        form = PlanForm(data=self._plan_form_data([first, second]))
        self.assertFalse(form.is_valid())
        self.assertIn("circular", str(form.errors).lower())

    def test_existing_plan_entitlement_changes_require_confirmation(self):
        plan = Plan.objects.create(name="Review Plan", slug="review-plan", tier="basic")
        data = self._plan_form_data([])
        data["name"] = plan.name
        data["slug"] = plan.slug
        data.pop("confirm_entitlement_change", None)
        form = PlanForm(data=data, instance=plan)
        self.assertFalse(form.is_valid())
        self.assertIn("confirm_entitlement_change", form.errors)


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

    def test_free_plan_displays_no_expiry_without_sentinel_day_count(self):
        free_plan = Plan(
            name="Basic",
            slug="basic-free",
            tier=Plan.TIER_FREE,
            is_free=True,
            duration_days=365,
        )
        subscription = Subscription(
            library=self.rural_lib,
            plan=free_plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=36500),
        )

        self.assertEqual(free_plan.duration_label, "No expiry")
        self.assertTrue(subscription.is_non_expiring)
        self.assertIsNone(subscription.days_remaining)
        self.assertFalse(subscription.is_expiring_soon)

        yearly_plan = Plan(
            name="Basic Annual",
            slug="basic-annual",
            tier=Plan.TIER_BASIC,
            is_free=False,
            duration_days=365,
        )
        self.assertEqual(yearly_plan.duration_label, "365 days")

    def test_unrestricted_access_before_company_plans_are_configured(self):
        self.assertFalse(company_plans_configured())
        self.assertTrue(library_has_active_subscription(self.inst_lib))
        self.assertTrue(library_has_active_subscription(self.rural_lib))

        for feat in (
            "student_portal",
            "teacher_portal",
            "advance_booking",
            "reports",
            "export",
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
        resp_txn = self.client.get(reverse("transactions:transaction_list"))
        self.assertEqual(resp_txn.status_code, 200)
        resp_rep = self.client.get(reverse("reports:overview"))
        self.assertEqual(resp_rep.status_code, 200)
        resp_exp = self.client.get(reverse("reports:export_books"))
        self.assertEqual(resp_exp.status_code, 200)
        resp_settings = self.client.get(reverse("accounts:settings"))
        self.assertEqual(resp_settings.status_code, 200)
        resp_settings_2 = self.client.get(reverse("accounts:settings"))
        self.assertEqual(resp_settings_2.status_code, 200)

    def test_strict_per_library_plan_gating_once_company_plans_exist(self):
        basic = Plan.objects.create(
            name="Basic",
            slug="basic",
            tier=Plan.TIER_BASIC,
            price=Decimal("499.00"),
            duration_days=30,
            is_active=True,
            is_draft=False,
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
            duration_days=30,
            is_active=True,
            is_draft=False,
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
        self.assertEqual(resp_exp_blocked.status_code, 403)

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

        inactive = Member.objects.create(
            owner=self.inst_user, first_name="Inactive", last_name="Member",
            email="inactive@example.com", phone="9876543211",
            date_of_birth=date(2004, 1, 15), role="student", status="inactive",
        )
        self.assertFalse(check_library_quota(self.inst_lib, "members", 1)[0])
        Member.objects.filter(pk=inactive.pk).delete()
        Member.objects.filter(email="a1@example.com", owner=self.inst_user).update(status="inactive")
        self.assertTrue(check_library_quota(self.inst_lib, "members", 1)[0])
        Member.objects.filter(email="a1@example.com", owner=self.inst_user).update(status="active")

        # Upgrade inst_lib to Pro -> Pro features & limits unlocked
        sub = self.inst_lib.subscription_detail
        sub.activate(pro)
        self.assertTrue(library_has_feature(self.inst_lib, "export"))
        self.assertTrue(library_has_feature(self.inst_lib, "student_portal"))
        ok_m2_pro, _ = check_library_quota(self.inst_lib, "members", 1)
        self.assertTrue(ok_m2_pro)
        resp_exp_ok = self.client.get(reverse("reports:export_books"))
        self.assertEqual(resp_exp_ok.status_code, 200)

        sub.expiry_date = date.today() - timedelta(days=1)
        sub.save(update_fields=["expiry_date", "updated_at"])
        self.assertFalse(library_has_active_subscription(self.inst_lib))
        self.assertFalse(check_library_quota(self.inst_lib, "members", 1)[0])

    def test_new_library_defaults_to_free_plan_not_paid_plan(self):
        free_plan = Plan.objects.create(
            name="BASIC",
            slug="free",
            tier=Plan.TIER_FREE,
            price=Decimal("0.00"),
            is_free=True,
            is_active=True,
            is_draft=False,
        )
        paid_plan = Plan.objects.create(
            name="Enterprise",
            slug="enterprise",
            tier=Plan.TIER_ENTERPRISE,
            price=Decimal("2999.00"),
            is_free=False,
            is_active=True,
            is_draft=False,
            allow_export=True,
            allow_custom_branding=True,
        )
        fresh_user = User.objects.create_user(
            username="fresh_lib_admin", email="fresh@example.com", password="!"
        )
        fresh_lib = Library.objects.create(
            user=fresh_user,
            library_name="Fresh Library",
            institute_type="Institution",
            institute_email="fresh@example.com",
            address="Main Street",
        )
        self.assertEqual(fresh_lib.subscription.plan, "free")
        self.assertFalse(fresh_lib.subscription.is_active)

        self.client.force_login(fresh_user)
        plans_resp = self.client.get(reverse("subscriptions:plans"))
        self.assertEqual(plans_resp.status_code, 200)
        fresh_lib.refresh_from_db()
        sub = fresh_lib.subscription_detail
        self.assertEqual(sub.plan_id, free_plan.pk)
        self.assertNotEqual(sub.plan_id, paid_plan.pk)
        self.assertEqual(sub.status, Subscription.STATUS_ACTIVE)
        self.assertFalse(fresh_lib.subscription.is_active)

    def test_new_library_does_not_activate_paid_plan_without_free_plan(self):
        paid_plan = Plan.objects.create(
            name="Enterprise",
            slug="enterprise",
            tier=Plan.TIER_ENTERPRISE,
            price=Decimal("2999.00"),
            is_free=False,
            is_active=True,
            is_draft=False,
        )
        fresh_user = User.objects.create_user(
            username="no_free_lib", email="nofree@example.com", password="!"
        )
        fresh_lib = Library.objects.create(
            user=fresh_user,
            library_name="No Free Lib",
            institute_type="Institution",
            institute_email="nofree@example.com",
            address="Main Street",
        )
        self.client.force_login(fresh_user)
        resp = self.client.get(reverse("subscriptions:plans"))
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Subscription.objects.filter(library=fresh_lib).exists())
        self.assertEqual(paid_plan.active_subscription_count, 0)

    def test_first_zero_cost_plan_auto_assigns_existing_libraries_and_enforces_limits(self):
        # 1. Before any plan exists: unlimited access, transactions page loads 200
        self.assertFalse(company_plans_configured())
        self.client.force_login(self.inst_user)
        self.assertEqual(self.client.get(reverse("transactions:transaction_list")).status_code, 200)
        self.assertTrue(check_library_quota(self.inst_lib, "members", 50)[0])

        # 2. Company creates its first published zero-cost free/trial plan
        free_trial = Plan.objects.create(
            name="Starter Free",
            slug="free",
            tier=Plan.TIER_FREE,
            price=Decimal("0.00"),
            is_active=True,
            is_draft=False,
            max_members=1,
            max_books=10,
            max_book_copies=15,
            allow_reports=True,
            allow_export=False,
        )
        self.assertTrue(free_trial.is_free)
        self.assertTrue(company_plans_configured())

        # Trigger assignment via company plan publish helper / first middleware request
        self.assertEqual(self.client.get(reverse("transactions:transaction_list")).status_code, 200)
        self.inst_lib.refresh_from_db()
        self.assertEqual(self.inst_lib.subscription_detail.plan_id, free_trial.pk)
        self.assertEqual(self.inst_lib.subscription.plan, "free")

        # Also batch-assigns any other existing library that has not visited yet
        from subscriptions.models import assign_free_plan_to_unsubscribed_libraries
        assign_free_plan_to_unsubscribed_libraries(free_trial)
        self.rural_lib.refresh_from_db()
        self.assertEqual(self.rural_lib.subscription_detail.plan_id, free_trial.pk)

        # Paid-only export is blocked (403)
        self.assertEqual(self.client.get(reverse("reports:export_books")).status_code, 403)

        # Configured quota (max_members=1) is strictly enforced
        Member.objects.create(
            owner=self.inst_user,
            first_name="Trial",
            last_name="One",
            email="trial1@example.com",
            phone="9876543210",
            date_of_birth=date(2004, 1, 15),
            role="student",
        )
        allowed, err = check_library_quota(self.inst_lib, "members", 1)
        self.assertFalse(allowed)
        self.assertIn("Member limit reached", err)

        # 3. Upgrading to a paid plan moves off free limits cleanly
        pro = Plan.objects.create(
            name="Pro",
            slug="pro",
            tier=Plan.TIER_PRO,
            price=Decimal("1999.00"),
            duration_days=30,
            is_active=True,
            is_draft=False,
            max_members=200,
            max_books=2000,
            max_book_copies=4000,
            allow_reports=True,
            allow_export=True,
        )
        # Re-saving free plan or adding another plan does NOT overwrite an active paid sub
        self.inst_lib.subscription_detail.activate(pro)
        free_trial.description = "Updated description"
        free_trial.save()
        self.inst_lib.refresh_from_db()
        self.assertEqual(self.inst_lib.subscription_detail.plan_id, pro.pk)
        self.assertTrue(check_library_quota(self.inst_lib, "members", 1)[0])
        self.assertEqual(self.client.get(reverse("reports:export_books")).status_code, 200)

    def test_admin_dashboard_remains_accessible_without_active_subscription_and_clean_403_ui(self):
        from accounts.models import LibraryRuleSettings

        LibraryRuleSettings.objects.update_or_create(
            library=self.inst_lib,
            defaults={"is_setup_complete": True},
        )
        Plan.objects.create(
            name="Enterprise",
            slug="enterprise-only",
            tier=Plan.TIER_ENTERPRISE,
            price=Decimal("2999.00"),
            is_free=False,
            is_active=True,
            is_draft=False,
        )
        self.client.force_login(self.inst_user)

        # Admin dashboard must remain accessible so library can navigate to Subscription Plans
        dash_resp = self.client.get(reverse("accounts:admin_dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        dash_html = dash_resp.content.decode("utf-8")
        self.assertIn("No Active Subscription Plan", dash_html)
        self.assertIn("Choose Subscription Plan", dash_html)
        self.assertIn("Subscription Plans", dash_html)
        self.assertNotIn("Issue Book", dash_html)

        # Grant granular entitlements -> ONLY granted buttons show in sidebar/dashboard
        from subscriptions.models import Feature, PlanEntitlement
        free_plan = Plan.objects.create(
            name="Starter Free",
            slug="free",
            tier=Plan.TIER_FREE,
            price=Decimal("0.00"),
            is_free=True,
            is_active=True,
            is_draft=False,
            feature_catalog_managed=True,
        )
        for fkey in ("library_dashboard", "book_list", "book_add", "circulation_history", "book_issue"):
            feat = Feature.objects.filter(key=fkey).first()
            if feat:
                PlanEntitlement.objects.update_or_create(plan=free_plan, feature=feat, defaults={"is_enabled": True})
        from subscriptions.models import ensure_library_free_subscription
        ensure_library_free_subscription(self.inst_lib)

        dash_free = self.client.get(reverse("accounts:admin_dashboard"))
        self.assertEqual(dash_free.status_code, 200)
        free_html = dash_free.content.decode("utf-8")
        self.assertIn("All Books", free_html)
        self.assertIn("Add New Book", free_html)
        self.assertIn("Issue Book", free_html)
        self.assertNotIn(reverse("transactions:overdue_list"), free_html)
        self.assertNotIn(reverse("members:members_active"), free_html)
        self.assertNotIn("Profit &amp; Loss", free_html)

        plans_resp = self.client.get(reverse("subscriptions:plans"))
        self.assertEqual(plans_resp.status_code, 200)

        # Gated feature still returns 403 with clean ASCII apostrophe & upgrade CTA
        gated_resp = self.client.get(reverse("reports:export_books"))
        self.assertEqual(gated_resp.status_code, 403)
        html = gated_resp.content.decode("utf-8")
        self.assertIn("This capability is not included in the library&#x27;s active subscription plan.", html)
        self.assertNotIn("â€™", html)
        self.assertIn(reverse("subscriptions:plans"), html)


class CentralizedFeatureControlSecurityTests(TestCase):
    def setUp(self):
        self.su = User.objects.create_superuser(
            username="company_su", email="su@dooars.test", password="!"
        )
        self.lib_a_user = User.objects.create_user(
            username="lib_alpha", email="alpha@dooars.test", password="!"
        )
        self.lib_a = Library.objects.create(
            user=self.lib_a_user,
            library_name="Alpha Inst",
            institute_type="Institution",
            institute_email="alpha@dooars.test",
            address="Main Road",
        )
        self.lib_b_user = User.objects.create_user(
            username="lib_beta", email="beta@dooars.test", password="!"
        )
        self.lib_b = Library.objects.create(
            user=self.lib_b_user,
            library_name="Beta Inst",
            institute_type="Institution",
            institute_email="beta@dooars.test",
            address="Station Road",
        )
        self.plan = Plan.objects.create(
            name="Starter Tier",
            slug="basic",
            tier=Plan.TIER_BASIC,
            price=Decimal("199.00"),
            billing_cycle="monthly",
            duration_days=30,
            is_active=True,
            is_draft=False,
            feature_catalog_managed=True,
        )
        for key in ("library_dashboard", "reports", "api_access", "security_controls", "backup_download"):
            feat = Feature.objects.get(key=key)
            PlanEntitlement.objects.create(plan=self.plan, feature=feat, is_enabled=True)
        for lib in (self.lib_a, self.lib_b):
            Subscription.objects.create(
                library=lib,
                plan=self.plan,
                status=Subscription.STATUS_ACTIVE,
                start_date=date.today(),
                expiry_date=date.today() + timedelta(days=30),
            )

    def test_four_level_priority_and_tenant_isolation(self):
        from subscriptions.features import evaluate_library_feature
        from subscriptions.models import FeatureAccessAuditLog, LibraryFeatureOverride

        reports_feat = Feature.objects.get(key="reports")
        export_feat = Feature.objects.get(key="data_export")

        # Baseline from Plan: reports included, data_export not included
        self.assertEqual(evaluate_library_feature(self.lib_a, "reports")["status_code"], "available")
        self.assertEqual(evaluate_library_feature(self.lib_a, "data_export")["status_code"], "not_in_plan")

        # Priority 2: Company grants data_export ONLY to Alpha -> Beta stays blocked
        self.client.force_login(self.su)
        ov_resp = self.client.post(
            reverse("superuser:library_feature_controls", args=[self.lib_a.pk]),
            {
                f"override_{export_feat.pk}": LibraryFeatureOverride.MODE_GRANT,
                f"override_{reports_feat.pk}": LibraryFeatureOverride.MODE_LOCK,
                "reason": "Enterprise exception & compliance lock",
            },
        )
        self.assertEqual(ov_resp.status_code, 302)
        ev_export_a = evaluate_library_feature(self.lib_a, "data_export")
        self.assertTrue(ev_export_a["allowed"])
        self.assertEqual(ev_export_a["status_code"], "enabled_by_company")
        self.assertFalse(evaluate_library_feature(self.lib_b, "data_export")["allowed"])

        ev_rep_a = evaluate_library_feature(self.lib_a, "reports")
        self.assertFalse(ev_rep_a["allowed"])
        self.assertEqual(ev_rep_a["status_code"], "locked_by_company")
        self.assertTrue(evaluate_library_feature(self.lib_b, "reports")["allowed"])

        # Priority 1: Global lock/disable overrides even Alpha's Custom Grant!
        gl_resp = self.client.post(
            reverse("superuser:feature_global_action", args=[export_feat.pk]),
            {"action": "lock", "reason": "Global maintenance"},
        )
        self.assertEqual(gl_resp.status_code, 302)
        ev_export_global = evaluate_library_feature(self.lib_a, "data_export")
        self.assertFalse(ev_export_global["allowed"])
        self.assertEqual(ev_export_global["status_code"], "locked_by_company")

        # Audit logs recorded
        self.assertTrue(FeatureAccessAuditLog.objects.filter(scope="override", library=self.lib_a, feature=export_feat).exists())
        self.assertTrue(FeatureAccessAuditLog.objects.filter(scope="global", feature=export_feat, action="global_locked").exists())

    def test_admin_cannot_bypass_company_lock_or_plan_via_settings_routes_or_api(self):
        from subscriptions.models import LibraryFeatureOverride

        # Lock reports for Alpha, leave fine_management & sms_notifications out of plan, lock backup_download globally
        reports_feat = Feature.objects.get(key="reports")
        backup_feat = Feature.objects.get(key="backup_download")
        LibraryFeatureOverride.objects.create(
            library=self.lib_a, feature=reports_feat, mode=LibraryFeatureOverride.MODE_LOCK, reason="Locked by company"
        )
        backup_feat.is_active = False
        backup_feat.save(update_fields=["is_active"])

        self.client.force_login(self.lib_a_user)

        # 1. Settings page exposes accurate status badges
        settings_resp = self.client.get(reverse("accounts:settings"))
        self.assertEqual(settings_resp.status_code, 200)
        settings_html = settings_resp.content.decode("utf-8")
        self.assertIn("Locked by Company", settings_html)
        self.assertIn("Disabled by Company", settings_html)
        self.assertIn("Not Included in Current Plan", settings_html)

        # 2. Crafted POST to Settings cannot enable fine_management, loan_renewal, or backup_download
        self.client.post(
            reverse("accounts:settings"),
            {"form_type": "fine", "auto_fine": "on", "allow_renewal": "on", "allow_advance_booking": "on"},
        )
        self.lib_a.rules.refresh_from_db()
        self.assertFalse(self.lib_a.rules.allow_advance_booking)

        self.client.post(
            reverse("accounts:settings"),
            {"form_type": "notifications", "weekly_database_backup": "on", "monthly_usage_report": "on"},
        )
        self.lib_a.notifications.refresh_from_db()
        self.assertFalse(self.lib_a.notifications.weekly_database_backup)
        self.assertFalse(self.lib_a.notifications.monthly_usage_report)

        # 3. Direct POST to tab-features cannot unlock company-locked reports
        self.client.post(
            reverse("accounts:settings"),
            {"form_type": "features", "enabled_feature": ["reports", "fine_management", "security_controls"]},
        )
        from subscriptions.features import library_has_feature
        self.assertFalse(library_has_feature(self.lib_a, "reports"))
        self.assertFalse(library_has_feature(self.lib_a, "fine_management"))
        self.assertTrue(library_has_feature(self.lib_a, "security_controls"))

        # 4. Direct route and REST API access are blocked with 403 (even Google Drive root route)
        self.assertEqual(self.client.get(reverse("reports:overview")).status_code, 403)
        self.assertEqual(self.client.get(reverse("gdrive_download_zip")).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/books/").status_code, 403)
        self.assertEqual(self.client.get("/api/v1/google-drive/").status_code, 403)

    def test_superuser_feature_access_hub_and_override_pages_render(self):
        self.client.force_login(self.su)
        hub_resp = self.client.get(reverse("superuser:feature_access_hub"))
        self.assertEqual(hub_resp.status_code, 200)
        self.assertIn("Centralized Feature Access Control", hub_resp.content.decode("utf-8"))
        ov_page = self.client.get(reverse("superuser:library_feature_controls", args=[self.lib_a.pk]))
        self.assertEqual(ov_page.status_code, 200)
        self.assertIn(self.lib_a.library_name, ov_page.content.decode("utf-8"))


class AutomaticPaidExpiryAndZeroPriceDowngradeTests(TestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(username="exp_lib_a", email="expa@dooars.test", password="!")
        self.lib_a = Library.objects.create(
            user=self.user_a,
            library_name="Expired College A",
            institute_type="Institution",
            institute_email="expa@dooars.test",
            address="College Road",
        )
        self.user_b = User.objects.create_user(username="act_lib_b", email="actb@dooars.test", password="!")
        self.lib_b = Library.objects.create(
            user=self.user_b,
            library_name="Active College B",
            institute_type="Institution",
            institute_email="actb@dooars.test",
            address="Station Road",
        )
        # Paid plans
        self.paid_pro = Plan.objects.create(
            name="Pro Campus",
            slug="pro-campus",
            tier=Plan.TIER_PRO,
            price=Decimal("1999.00"),
            billing_cycle=Plan.BILLING_MONTHLY,
            duration_days=30,
            is_active=True,
            is_draft=False,
            max_members=500,
            allow_reports=True,
            allow_export=True,
        )
        self.paid_ent = Plan.objects.create(
            name="Enterprise Campus",
            slug="enterprise-campus",
            tier=Plan.TIER_ENTERPRISE,
            price=Decimal("3999.00"),
            billing_cycle=Plan.BILLING_MONTHLY,
            duration_days=30,
            is_active=True,
            is_draft=False,
            max_members=5000,
            allow_reports=True,
            allow_export=True,
        )

    def _create_zero_plan(self, name="Institutional Community Tier", slug="community-zero", tier="", display_order=0):
        return Plan.objects.create(
            name=name,
            slug=slug,
            tier=tier,
            price=Decimal("0.00"),
            billing_cycle=Plan.BILLING_MONTHLY,
            duration_days=30,
            display_order=display_order,
            is_active=True,
            is_draft=False,
            max_members=10,
            allow_reports=True,
            allow_export=False,
        )

    def test_active_paid_subscription_is_not_downgraded(self):
        from subscriptions.expiry_sync import run_expiry_sync_now
        from subscriptions.models import SubscriptionHistory

        zero_plan = self._create_zero_plan()
        sub = Subscription.objects.create(
            library=self.lib_a,
            plan=self.paid_pro,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today() - timedelta(days=5),
            expiry_date=date.today() + timedelta(days=25),
        )
        stats = run_expiry_sync_now()
        self.assertEqual(stats["downgraded"], 0)
        sub.refresh_from_db()
        self.assertEqual(sub.plan_id, self.paid_pro.pk)
        self.assertEqual(sub.status, Subscription.STATUS_ACTIVE)
        self.assertNotEqual(sub.plan_id, zero_plan.pk)
        self.assertFalse(SubscriptionHistory.objects.filter(library=self.lib_a).exists())

    def test_expired_paid_subscription_downgrades_to_zero_price_plan_and_preserves_history(self):
        from subscriptions.expiry_sync import run_expiry_sync_now
        from subscriptions.models import Payment, SubscriptionHistory
        from superuser.models import BillingTransaction, Invoice

        # Use a custom ₹0 plan name ("Community Starter") so no hardcoded Free/Basic name is needed
        zero_plan = self._create_zero_plan(name="Community Starter", slug="community-starter", tier="", display_order=1)

        old_start = date.today() - timedelta(days=35)
        old_expiry = date.today() - timedelta(days=5)
        sub_a = Subscription.objects.create(
            library=self.lib_a,
            plan=self.paid_pro,
            status=Subscription.STATUS_ACTIVE,
            start_date=old_start,
            expiry_date=old_expiry,
            renewal_count=2,
        )
        sub_a._sync_accounts_subscription()
        acc_sub_a = self.lib_a.subscription

        # Preserve prior Payment, Invoice & BillingTransaction
        prior_payment = Payment.objects.create(
            library=self.lib_a,
            plan=self.paid_pro,
            subscription=sub_a,
            amount=Decimal("1999.00"),
            status=Payment.STATUS_SUCCESS,
            gateway_payment_id="pay_prior_001",
        )
        prior_invoice = Invoice.objects.create(
            library=self.lib_a,
            accounts_subscription=acc_sub_a,
            plan_name=self.paid_pro.slug,
            status=Invoice.STATUS_PAID,
            amount=Decimal("1999.00"),
            period_start=old_start,
            period_end=old_expiry,
            due_date=old_start,
        )
        prior_tx = BillingTransaction.objects.create(
            library=self.lib_a,
            accounts_subscription=acc_sub_a,
            invoice=prior_invoice,
            plan_name=self.paid_pro.slug,
            reference="SUB-PRIOR001",
            status=BillingTransaction.STATUS_PAID,
            amount=Decimal("1999.00"),
        )

        # Library B has an active paid subscription -> must stay untouched (tenant isolation)
        sub_b = Subscription.objects.create(
            library=self.lib_b,
            plan=self.paid_ent,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today() - timedelta(days=3),
            expiry_date=date.today() + timedelta(days=27),
        )

        # Run expiry sync twice -> only Library A downgraded, zero duplicate history!
        first_stats = run_expiry_sync_now()
        self.assertEqual(first_stats["checked"], 1)
        self.assertEqual(first_stats["downgraded"], 1)

        second_stats = run_expiry_sync_now()
        self.assertEqual(second_stats["downgraded"], 0)

        sub_a.refresh_from_db()
        sub_b.refresh_from_db()
        self.assertEqual(sub_a.plan_id, zero_plan.pk)
        self.assertEqual(sub_a.status, Subscription.STATUS_ACTIVE)
        self.assertTrue(sub_a.is_non_expiring)
        self.assertEqual(get_active_plan(self.lib_a).pk, zero_plan.pk)

        # Tenant B untouched
        self.assertEqual(sub_b.plan_id, self.paid_ent.pk)
        self.assertEqual(sub_b.status, Subscription.STATUS_ACTIVE)

        # Paid feature (export) restricted immediately per ₹0 plan
        self.assertFalse(library_has_feature(self.lib_a, "export"))
        self.assertTrue(library_has_feature(self.lib_b, "export"))

        # SubscriptionHistory preserved exactly once
        histories = list(SubscriptionHistory.objects.filter(library=self.lib_a))
        self.assertEqual(len(histories), 1)
        h = histories[0]
        self.assertEqual(h.previous_plan_id, self.paid_pro.pk)
        self.assertEqual(h.previous_plan_name, "Pro Campus")
        self.assertEqual(h.previous_plan_price, Decimal("1999.00"))
        self.assertEqual(h.new_plan_id, zero_plan.pk)
        self.assertEqual(h.previous_status, Subscription.STATUS_EXPIRED)
        self.assertEqual(h.period_start, old_start)
        self.assertEqual(h.period_end, old_expiry)

        # Prior Payment, Invoice, BillingTransaction preserved untouched
        self.assertTrue(Payment.objects.filter(pk=prior_payment.pk, status=Payment.STATUS_SUCCESS).exists())
        self.assertTrue(Invoice.objects.filter(pk=prior_invoice.pk, status=Invoice.STATUS_PAID).exists())
        self.assertTrue(BillingTransaction.objects.filter(pk=prior_tx.pk, status=BillingTransaction.STATUS_PAID).exists())

        # UI: Plans & My Subscription show ₹0 plan as Current Plan + paid plans selectable + history shown
        self.client.force_login(self.user_a)
        plans_resp = self.client.get(reverse("subscriptions:plans"))
        self.assertEqual(plans_resp.status_code, 200)
        plans_html = plans_resp.content.decode("utf-8")
        self.assertIn("Community Starter", plans_html)
        self.assertIn("Previous Paid Plan Expired", plans_html)
        self.assertIn("Choose Pro Campus", plans_html)
        self.assertIn("Choose Enterprise Campus", plans_html)

        my_sub_resp = self.client.get(reverse("subscriptions:my_subscription"))
        self.assertEqual(my_sub_resp.status_code, 200)
        my_sub_html = my_sub_resp.content.decode("utf-8")
        self.assertIn("Community Starter", my_sub_html)
        self.assertIn("Subscription History", my_sub_html)
        self.assertIn("Pro Campus", my_sub_html)

        # Future purchase / upgrade to Paid Plan works cleanly from ₹0 plan
        checkout_get = self.client.get(reverse("subscriptions:checkout", args=[self.paid_pro.slug]))
        self.assertEqual(checkout_get.status_code, 200)
        new_pay = Payment.objects.create(
            library=self.lib_a,
            plan=self.paid_pro,
            amount=self.paid_pro.price,
            status=Payment.STATUS_PENDING,
        )
        new_pay.mark_success()
        sub_a.refresh_from_db()
        self.assertEqual(sub_a.plan_id, self.paid_pro.pk)
        self.assertEqual(sub_a.status, Subscription.STATUS_ACTIVE)
        self.assertTrue(library_has_feature(self.lib_a, "export"))

    def test_multiple_zero_price_plans_follow_default_config_and_missing_zero_plan_logs_error(self):
        from subscriptions.expiry_sync import run_expiry_sync_now

        # 1. No ₹0 plan exists -> logs ERROR, does NOT create any Plan, sets status Expired
        sub = Subscription.objects.create(
            library=self.lib_a,
            plan=self.paid_pro,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today() - timedelta(days=40),
            expiry_date=date.today() - timedelta(days=10),
        )
        plan_count_before = Plan.objects.count()
        with self.assertLogs("subscriptions", level="ERROR") as logs:
            stats = run_expiry_sync_now()
        self.assertEqual(stats["missing_free_plan"], 1)
        self.assertEqual(Plan.objects.count(), plan_count_before)
        self.assertTrue(any("no published active zero-price" in msg.lower() for msg in logs.output))
        sub.refresh_from_db()
        self.assertEqual(sub.status, Subscription.STATUS_EXPIRED)
        self.assertEqual(sub.plan_id, self.paid_pro.pk)

        # 2. Multiple ₹0 plans added -> selects deterministic default by display_order, id (never guesses)
        zero_secondary = self._create_zero_plan(name="Zero Tier B", slug="zero-b", display_order=5)
        zero_primary = self._create_zero_plan(name="Zero Tier A", slug="zero-a", display_order=1)
        stats_after = run_expiry_sync_now()
        self.assertEqual(stats_after["downgraded"], 1)
        sub.refresh_from_db()
        self.assertEqual(sub.plan_id, zero_primary.pk)
        self.assertNotEqual(sub.plan_id, zero_secondary.pk)
        self.assertEqual(sub.status, Subscription.STATUS_ACTIVE)

