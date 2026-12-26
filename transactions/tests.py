from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.models import Library
from books.models import Book, BookCopy
from members.models import Member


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
