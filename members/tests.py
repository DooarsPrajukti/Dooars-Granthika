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
