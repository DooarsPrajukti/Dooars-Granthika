from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.models import Library
from books.models import Book
from members.models import Member, Transaction as LegacyTransaction
from transactions.models import Transaction

User = get_user_model()


class MemberDetailTemplateTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="lib_admin", password="secret")
        self.library = Library.objects.create(
            user=self.owner,
            library_name="Test Library",
            institute_name="Test Institute",
            institute_type="Institution",
            institute_email="lib@example.com",
            address="Main Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.library.rules.is_setup_complete = True
        self.library.rules.save()

        self.member = Member.objects.create(
            owner=self.owner,
            role="teacher",
            member_id="DGSTCTC12266887",
            first_name="Ashim",
            last_name="Bakshi",
            email="ashim@example.com",
            phone="9876543210",
            date_of_birth=date(1990, 1, 1),
            gender="M",
        )
        self.client.force_login(self.owner)

    def test_member_detail_renders_transactions_app_record_without_book_title(self):
        book = Book.objects.create(
            owner=self.owner,
            isbn="9788121924405",
            title="A Textbook of Electrical Technology Volume I",
            author="B. L. Theraja & A. K. Theraja",
        )
        Transaction.objects.create(
            library=self.library,
            member=self.member,
            book=book,
            issue_date=date.today() - timedelta(days=5),
            due_date=date.today() + timedelta(days=9),
            status=Transaction.STATUS_ISSUED,
        )

        resp = self.client.get(reverse("members:member_detail", args=[self.member.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "A Textbook of Electrical Technology Volume I")
        self.assertContains(resp, "B. L. Theraja &amp; A. K. Theraja")

    def test_member_detail_renders_legacy_member_transaction_fallback(self):
        LegacyTransaction.objects.create(
            owner=self.owner,
            member=self.member,
            book_title="Legacy Book Title",
            book_author="Legacy Author",
            due_date=date.today() + timedelta(days=7),
            status="issued",
        )

        # Force fallback by testing template rendering with legacy transaction in context
        from django.template.loader import render_to_string
        from django.test import RequestFactory

        request = RequestFactory().get(reverse("members:member_detail", args=[self.member.pk]))
        request.user = self.owner
        html = render_to_string(
            "members/member_detail.html",
            {
                "member": self.member,
                "has_photo": False,
                "transactions": LegacyTransaction.objects.filter(member=self.member),
                "portal_eligible": False,
                "blocking_reasons": {"has_blocking": False},
            },
            request=request,
        )
        self.assertIn("Legacy Book Title", html)
        self.assertIn("Legacy Author", html)


class TeacherRetirementClearanceTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="ret_admin", password="secret")
        self.library = Library.objects.create(
            user=self.owner,
            library_name="Ret Library",
            institute_name="Ret Institute",
            institute_type="Institution",
            institute_email="ret@example.com",
            address="Main Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.library.rules.is_setup_complete = True
        self.library.rules.save()

        from members.models import Department
        self.dept = Department.objects.create(owner=self.owner, name="Electrical")

        self.teacher = Member.objects.create(
            owner=self.owner,
            role="teacher",
            member_id="DGRETTC12260001",
            first_name="Ashim",
            last_name="Bakshi",
            email="ashim.ret@example.com",
            phone="9876543211",
            date_of_birth=date(1968, 1, 1),
            gender="M",
            department=self.dept,
        )
        self.client.force_login(self.owner)
        self.base_payload = {
            "role": "teacher",
            "first_name": self.teacher.first_name,
            "last_name": self.teacher.last_name,
            "email": self.teacher.email,
            "phone": self.teacher.phone,
            "date_of_birth": "1968-01-01",
            "gender": "M",
            "department": str(self.dept.pk),
        }

    def test_retirement_blocked_until_library_clearance_completed(self):
        book = Book.objects.create(
            owner=self.owner,
            isbn="9788121924406",
            title="Power Systems",
            author="V. K. Mehta",
        )
        txn = Transaction.objects.create(
            library=self.library,
            member=self.teacher,
            book=book,
            issue_date=date.today() - timedelta(days=3),
            due_date=date.today() + timedelta(days=11),
            status=Transaction.STATUS_ISSUED,
        )

        # 1. Cannot mark Retired while book is issued
        resp_loan = self.client.post(
            reverse("members:member_edit", args=[self.teacher.pk]),
            {**self.base_payload, "status": "retired"},
        )
        self.assertEqual(resp_loan.status_code, 200)
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.status, "active")

        # 2. Return book, but clearance_status is still 'pending' -> still blocked
        txn.status = Transaction.STATUS_RETURNED
        txn.return_date = date.today()
        txn.save(update_fields=["status", "return_date"])

        resp_pending = self.client.post(
            reverse("members:member_edit", args=[self.teacher.pk]),
            {**self.base_payload, "status": "retired"},
        )
        self.assertEqual(resp_pending.status_code, 200)
        self.assertContains(
            resp_pending,
            "Library clearance is required before retiring this teacher",
        )
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.status, "active")

        # 3. Complete library clearance with target_status=retired -> succeeds & downloads certificate
        clr_resp = self.client.post(
            reverse("members:issue_clearance", args=[self.teacher.pk]),
            data='{"confirm": true, "target_status": "retired"}',
            content_type="application/json",
        )
        self.assertEqual(clr_resp.status_code, 200)
        clr_data = clr_resp.json()
        self.assertTrue(clr_data["success"])
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.clearance_status, "cleared")
        self.assertEqual(self.teacher.status, "retired")
        self.assertIsNotNone(self.teacher.retired_at)

        cert_resp = self.client.get(clr_data["certificate_url"])
        self.assertEqual(cert_resp.status_code, 200)
        self.assertIn(
            cert_resp["Content-Type"],
            ("application/pdf", "text/plain"),
        )

    def test_previously_cleared_teacher_can_retire_via_edit_if_no_new_dues(self):
        self.teacher.clearance_status = "cleared"
        self.teacher.save(update_fields=["clearance_status"])

        resp = self.client.post(
            reverse("members:member_edit", args=[self.teacher.pk]),
            {**self.base_payload, "status": "retired"},
        )
        self.assertRedirects(resp, reverse("members:member_detail", args=[self.teacher.pk]))
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.status, "retired")
