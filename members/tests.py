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


class Module1MemberIdCardImportPromoteTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="m1_admin", password="secret")
        self.library = Library.objects.create(
            user=self.owner,
            library_name="Dooars Central",
            institute_name="Dooars Inst",
            institute_type="Institution",
            institute_email="m1@example.com",
            address="Main Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.library.rules.is_setup_complete = True
        self.library.rules.save()
        self.client.force_login(self.owner)

    def test_member_and_portal_id_card_pdf(self):
        from portal.services import provision_portal_account

        stu = Member.objects.create(
            owner=self.owner,
            role="student",
            member_id="DGDOOST12261111",
            first_name="Suman",
            last_name="Roy",
            email="suman.id@example.com",
            phone="9876543215",
            date_of_birth=date(2004, 3, 10),
            gender="M",
        )
        resp = self.client.get(reverse("members:member_id_card", args=[stu.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertTrue(resp.content.startswith(b"%PDF"))

        portal_user, _, _ = provision_portal_account(stu, library=self.library, send_email=False)
        self.client.force_login(portal_user)
        p_resp = self.client.get(reverse("portal:id_card"))
        self.assertEqual(p_resp.status_code, 200)
        self.assertTrue(p_resp.content.startswith(b"%PDF"))

    def test_bulk_member_import_csv_and_template(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        tpl_resp = self.client.get(reverse("members:download_member_import_template"))
        self.assertEqual(tpl_resp.status_code, 200)
        self.assertIn("spreadsheetml", tpl_resp["Content-Type"])

        csv_body = (
            "First Name,Last Name,Email,Phone,Date of Birth,Gender,Role,Department,Course,Academic Year,Semester,Roll Number,Admission Year\n"
            "Ankit,Das,ankit.bulk@example.com,9876501122,2005-01-15,M,student,CSE,B.Tech,1st Year,Semester 1,CS01,2025\n"
            "Bad,Row,bad-email,123,2005-01-15,M,student,,,,,,\n"
        ).encode("utf-8")
        upload = SimpleUploadedFile("members.csv", csv_body, content_type="text/csv")

        prev_resp = self.client.post(
            reverse("members:member_import_bulk"),
            {"step": "upload", "import_file": upload},
        )
        self.assertEqual(prev_resp.status_code, 200)
        self.assertEqual(prev_resp.context["new_count"], 1)
        self.assertEqual(prev_resp.context["err_count"], 1)

        rows = prev_resp.context["rows"]
        valid_row = str(rows[0]["row"])
        conf_resp = self.client.post(
            reverse("members:member_import_bulk"),
            {"step": "confirm", "selected_rows": [valid_row]},
        )
        self.assertRedirects(conf_resp, reverse("members:members_list"))
        self.assertTrue(Member.objects.filter(owner=self.owner, email="ankit.bulk@example.com").exists())

    def test_batch_promote_and_passout_skips_dues(self):
        from members.models import AcademicYear, Semester

        y1 = AcademicYear.objects.create(owner=self.owner, name="1st Year")
        y2 = AcademicYear.objects.create(owner=self.owner, name="2nd Year")
        s1 = Semester.objects.create(owner=self.owner, name="Semester 1")
        s2 = Semester.objects.create(owner=self.owner, name="Semester 2")

        s_clean = Member.objects.create(
            owner=self.owner, role="student", member_id="DGDOOST12262001",
            first_name="Clean", last_name="Stu", email="clean@example.com",
            phone="9876543201", date_of_birth=date(2005, 1, 1), gender="M",
            year=y1, semester=s1,
        )
        s_due = Member.objects.create(
            owner=self.owner, role="student", member_id="DGDOOST12262002",
            first_name="Due", last_name="Stu", email="due.stu@example.com",
            phone="9876543202", date_of_birth=date(2005, 1, 2), gender="F",
            year=y1, semester=s1,
        )

        self.client.post(
            reverse("members:member_batch_promote"),
            {
                "batch_action": "promote",
                "target_year": str(y2.pk),
                "target_semester": str(s2.pk),
                "member_ids": [str(s_clean.pk), str(s_due.pk)],
            },
        )
        s_clean.refresh_from_db()
        s_due.refresh_from_db()
        self.assertEqual(s_clean.year, y2)
        self.assertEqual(s_due.semester, s2)

        book = Book.objects.create(owner=self.owner, isbn="9780000000011", title="Batch Book", author="Auth")
        Transaction.objects.create(
            library=self.library, member=s_due, book=book,
            issue_date=date.today(), due_date=date.today() + timedelta(days=7),
            status=Transaction.STATUS_ISSUED,
        )
        self.client.post(
            reverse("members:member_batch_promote"),
            {
                "batch_action": "passout",
                "only_no_dues": "1",
                "member_ids": [str(s_clean.pk), str(s_due.pk)],
            },
        )
        s_clean.refresh_from_db()
        s_due.refresh_from_db()
        self.assertEqual(s_clean.status, "passout")
        self.assertEqual(s_clean.clearance_status, "cleared")
        self.assertEqual(s_due.status, "active")

    def test_security_portal_user_blocked_from_members_admin_and_corrupt_photo_id_card(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from portal.services import provision_portal_account

        stu = Member.objects.create(
            owner=self.owner, role="student", member_id="DGDOOST12269991",
            first_name="Sec", last_name="Stu", email="sec.stu@example.com",
            phone="9876543288", date_of_birth=date(2005, 1, 1), gender="M",
            photo=b"NOT_A_VALID_IMAGE_BYTES",
        )
        # Corrupt photo falls back cleanly on ID Card PDF generation
        id_resp = self.client.get(reverse("members:member_id_card", args=[stu.pk]))
        self.assertEqual(id_resp.status_code, 200)
        self.assertTrue(id_resp.content.startswith(b"%PDF"))

        # Future DOB in bulk import is rejected as row error
        future_csv = (
            "First Name,Last Name,Email,Phone,Date of Birth,Gender,Role\n"
            "Future,Kid,future@example.com,9876501199,2099-01-01,M,student\n"
        ).encode("utf-8")
        prev = self.client.post(
            reverse("members:member_import_bulk"),
            {"step": "upload", "import_file": SimpleUploadedFile("f.csv", future_csv, content_type="text/csv")},
        )
        self.assertEqual(prev.context["err_count"], 1)

        # Portal user cannot access members admin routes
        p_user, _, _ = provision_portal_account(stu, library=self.library, send_email=False)
        self.client.force_login(p_user)
        for url_name in ("members:members_list", "members:member_add", "members:member_import_bulk", "members:member_batch_promote"):
            resp = self.client.get(reverse(url_name))
            self.assertRedirects(resp, reverse("portal:student_dashboard"))
