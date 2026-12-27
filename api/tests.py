from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import Library
from books.models import Book, Category
from books.services import create_book_copies
from core.email_service import send_basic_email_sync
from members.models import Department, Member
from portal.services import provision_portal_account
from subscriptions.models import Plan, Subscription

User = get_user_model()


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class FullProjectDRFAPITests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="api_admin", email="api.admin@example.com", password="Password123!"
        )
        self.library = Library.objects.create(
            user=self.admin,
            library_name="Dooars API Library",
            institute_name="Dooars Institute",
            institute_type="Institution",
            institute_email="api.lib@example.com",
            address="Main Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.library.rules.is_setup_complete = True
        self.library.rules.save()

        self.pro_plan = Plan.objects.create(
            name="Pro API",
            slug="pro-api",
            tier=Plan.TIER_PRO,
            price=999,
            duration_days=30,
            is_active=True,
            is_draft=False,
            allow_student_portal=True,
            allow_teacher_portal=True,
            allow_advance_booking=True,
            allow_reports=True,
            allow_export=True,
            allow_api_access=True,
        )
        Subscription.objects.create(
            library=self.library,
            plan=self.pro_plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )

        self.dept = Department.objects.create(owner=self.admin, name="Computer Science")
        self.teacher = Member.objects.create(
            owner=self.admin,
            role="teacher",
            member_id="DGDOOTC12267777",
            first_name="Kunal",
            last_name="Das",
            email="kunal.api@example.com",
            phone="9876543210",
            date_of_birth=date(1988, 1, 1),
            gender="M",
            department=self.dept,
        )
        self.t_user, self.t_pw, _ = provision_portal_account(
            self.teacher, library=self.library, send_email=False
        )

        # Second tenant to verify strict tenant isolation
        self.other_admin = User.objects.create_user(
            username="other_api", email="other@example.com", password="Password123!"
        )
        self.other_library = Library.objects.create(
            user=self.other_admin,
            library_name="Other Lib",
            institute_name="Other Inst",
            institute_type="Institution",
            institute_email="other.lib@example.com",
            address="Road",
            district="Jalpaiguri",
            state="WB",
            country="India",
        )
        Subscription.objects.create(
            library=self.other_library,
            plan=self.pro_plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )

    def _auth_jwt(self, username: str, password: str) -> str:
        resp = self.client.post(
            reverse("api:token_obtain_pair"),
            {"username": username, "password": password},
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        return resp.data["access"]

    def test_member_api_cannot_create_or_reactivate_above_active_plan_limit(self):
        self.pro_plan.max_members = 1
        self.pro_plan.save(update_fields=["max_members", "updated_at"])
        inactive = Member.objects.create(
            owner=self.admin, role="student", first_name="Inactive", last_name="Applicant",
            email="inactive.api@example.com", phone="9876543211", date_of_birth=date(2005, 1, 1),
            status="inactive",
        )
        token = self._auth_jwt("api_admin", "Password123!")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

        created = self.client.post(reverse("api:member-list"), {
            "role": "student", "first_name": "Blocked", "last_name": "Member",
            "email": "blocked.api@example.com", "phone": "9876543212",
            "date_of_birth": "2005-02-02", "gender": "M",
        }, format="json")
        self.assertEqual(created.status_code, status.HTTP_403_FORBIDDEN)

        reactivated = self.client.patch(
            reverse("api:member-detail", args=[inactive.pk]), {"status": "active"}, format="json"
        )
        self.assertEqual(reactivated.status_code, status.HTTP_400_BAD_REQUEST)
        inactive.refresh_from_db()
        self.assertEqual(inactive.status, "inactive")
        self.assertEqual(Member.objects.filter(owner=self.admin, status="active").count(), 1)

    def test_jwt_and_otp_login_plus_me_and_openapi_schema(self):
        # 1. Standard JWT login + /api/v1/auth/me/
        token = self._auth_jwt("api_admin", "Password123!")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        me_resp = self.client.get(reverse("api:me"))
        self.assertEqual(me_resp.status_code, 200)
        self.assertEqual(me_resp.data["role"], "library_admin")
        self.assertEqual(me_resp.data["library"]["library_name"], "Dooars API Library")

        # 2. Passwordless Email OTP -> JWT flow for Portal Teacher
        self.client.credentials()
        with patch("core.email_service.send_basic_email", side_effect=send_basic_email_sync):
            otp_req = self.client.post(
                reverse("api:otp_request"),
                {"identifier": self.teacher.member_id},
                format="json",
            )
        self.assertEqual(otp_req.status_code, 200)
        self.assertTrue(otp_req.data["sent"])
        import re
        otp_code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)

        otp_ver = self.client.post(
            reverse("api:otp_verify"),
            {"identifier": self.teacher.member_id, "otp_code": otp_code},
            format="json",
        )
        self.assertEqual(otp_ver.status_code, 200)
        self.assertIn("access", otp_ver.data)

        # 3. OpenAPI schema endpoint generates cleanly
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        schema_resp = self.client.get(reverse("api:schema"))
        self.assertEqual(schema_resp.status_code, 200)

    def test_books_members_transactions_finance_audit_and_isolation(self):
        token = self._auth_jwt("api_admin", "Password123!")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

        # Create category & book (with 2 physical copies)
        cat_resp = self.client.post(reverse("api:category-list"), {"name": "Algorithms"}, format="json")
        self.assertEqual(cat_resp.status_code, 201)
        book_resp = self.client.post(
            reverse("api:book-list"),
            {
                "title": "Introduction to Algorithms",
                "author": "CLRS",
                "isbn": "9780262046305",
                "category": cat_resp.data["id"],
                "total_copies": 2,
                "shelf_location": "A-10",
            },
            format="json",
        )
        self.assertEqual(book_resp.status_code, 201)
        book_id = book_resp.data["id"]
        self.assertEqual(book_resp.data["copy_count"], 2)

        copies_resp = self.client.get(reverse("api:book-copies", args=[book_id]))
        copy_id = copies_resp.data[0]["copy_id"]

        # Issue book via REST API
        issue_resp = self.client.post(
            reverse("api:transaction-issue"),
            {"member_id": self.teacher.member_id, "copy_id": copy_id},
            format="json",
        )
        self.assertEqual(issue_resp.status_code, 201)
        txn_id = issue_resp.data["id"]

        # Scan lookup finds the active transaction
        scan_resp = self.client.get(reverse("api:transaction-scan-lookup"), {"code": copy_id})
        self.assertEqual(scan_resp.status_code, 200)
        self.assertTrue(scan_resp.data["found"])

        # Cannot retire teacher before clearance
        retire_blocked = self.client.patch(
            reverse("api:member-detail", args=[self.teacher.pk]),
            {"status": "retired"},
            format="json",
        )
        self.assertEqual(retire_blocked.status_code, 400)

        # Return damaged book with damage fine -> collect cash via Finance API
        ret_resp = self.client.post(
            reverse("api:transaction-return-book", args=[txn_id]),
            {"condition": "damaged", "damage_charge": "150.00"},
            format="json",
        )
        self.assertEqual(ret_resp.status_code, 200)

        fines_resp = self.client.get(reverse("api:fine-list"), {"status": "unpaid"})
        self.assertEqual(fines_resp.data["count"], 1)
        fine_pk = fines_resp.data["results"][0]["id"]

        pay_resp = self.client.post(
            reverse("api:fine-collect-cash", args=[fine_pk]),
            {"method": "cash"},
            format="json",
        )
        self.assertEqual(pay_resp.status_code, 200)
        self.assertEqual(pay_resp.data["status"], "success")

        # Issue clearance -> teacher can now retire
        clr_resp = self.client.post(
            reverse("api:member-issue-clearance", args=[self.teacher.pk]),
            {"target_status": "retired"},
            format="json",
        )
        self.assertEqual(clr_resp.status_code, 200)
        self.assertEqual(clr_resp.data["clearance_status"], "cleared")
        self.assertEqual(clr_resp.data["status"], "retired")

        # Vendor & Book Purchase -> auto Expense
        v_resp = self.client.post(reverse("api:vendor-list"), {"name": "MIT Press"}, format="json")
        self.assertEqual(v_resp.status_code, 201)
        p_resp = self.client.post(
            reverse("api:book-purchase-list"),
            {
                "vendor": v_resp.data["id"],
                "title_snapshot": "CLRS 4e",
                "quantity": 2,
                "unit_cost": "500.00",
                "total_amount": "1000.00",
                "payment_status": "paid",
            },
            format="json",
        )
        self.assertEqual(p_resp.status_code, 201)
        self.assertIsNotNone(p_resp.data["expense"])

        # Dashboard Summary KPI endpoint
        dash_resp = self.client.get(reverse("api:dashboard_summary"))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertEqual(dash_resp.data["total_books"], 1)
        self.assertEqual(dash_resp.data["today_collection"], "150.00")

        # Cross-tenant isolation check: other_admin sees 0 books
        other_tok = self._auth_jwt("other_api", "Password123!")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {other_tok}")
        other_books = self.client.get(reverse("api:book-list"))
        self.assertEqual(other_books.status_code, 200)
        self.assertEqual(other_books.data["count"], 0)
        self.assertEqual(self.client.get(reverse("api:book-detail", args=[book_id])).status_code, 404)

        # Locked feature via company override blocks even JWT-authenticated requests
        from subscriptions.models import Feature, LibraryFeatureOverride
        book_list_feat = Feature.objects.get(key="book_list")
        LibraryFeatureOverride.objects.create(
            library=self.other_library,
            feature=book_list_feat,
            mode=LibraryFeatureOverride.MODE_LOCK,
            reason="API feature locked by company",
        )
        self.assertEqual(self.client.get(reverse("api:book-list")).status_code, 403)

    def test_portal_drf_endpoints_and_role_isolation(self):
        # Create book for portal interaction
        b = Book.objects.create(
            owner=self.admin, title="Operating Systems", author="Silberschatz", isbn="9781119800361"
        )
        create_book_copies(b, "DOO", 1)

        t_token = self._auth_jwt(self.t_user.username, self.t_pw)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {t_token}")

        # Portal user CANNOT hit Admin endpoints
        self.assertEqual(self.client.get(reverse("api:book-list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("api:member-list")).status_code, 403)

        # Portal user CAN browse books, review, prebook, request book, check fines, & Drive status
        p_books = self.client.get(reverse("api:portal-book-list"))
        self.assertEqual(p_books.status_code, 200)
        self.assertEqual(p_books.data["count"], 1)

        rev = self.client.post(
            reverse("api:portal-book-reviews", args=[b.pk]),
            {"rating": 5, "review_text": "Great OS text"},
            format="json",
        )
        self.assertEqual(rev.status_code, 201)

        pb = self.client.post(reverse("api:portal-book-prebook", args=[b.pk]), format="json")
        self.assertEqual(pb.status_code, 201)

        br = self.client.post(
            reverse("api:portal-book-request-list"),
            {"title": "Distributed Systems", "author": "Tanenbaum"},
            format="json",
        )
        self.assertEqual(br.status_code, 201)

        drv = self.client.get(reverse("api:google_drive"))
        self.assertEqual(drv.status_code, 200)
        self.assertEqual(drv.data["target_folder_name"], "Dooars-Granthika - Kunal Das (DGDOOTC12267777)")
