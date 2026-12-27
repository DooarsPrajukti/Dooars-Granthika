from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Library
from books.models import Book
from members.models import Member, Transaction as LegacyTransaction
from transactions.models import Transaction

User = get_user_model()


@override_settings(SECURE_SSL_REDIRECT=False)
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


@override_settings(SECURE_SSL_REDIRECT=False)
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


@override_settings(SECURE_SSL_REDIRECT=False)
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
        # Default endpoint returns Digital Card PNG; Paper Card is requested explicitly via ?card_type=paper
        default_resp = self.client.get(reverse("members:member_id_card", args=[stu.pk]))
        self.assertEqual(default_resp.status_code, 200)
        self.assertEqual(default_resp["Content-Type"], "image/png")
        self.assertTrue(default_resp.content.startswith(b"\x89PNG"))

        resp = self.client.get(reverse("members:member_id_card", args=[stu.pk]) + "?card_type=paper")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertTrue(resp.content.startswith(b"%PDF"))
        self.assertIn("membership_card_A5_", resp.get("Content-Disposition", ""))
        # Verify A5 landscape dimensions (~595.3 x 419.5 pt), CMYK / TrimBox & Inside book-fold layout
        self.assertRegex(resp.content.decode("latin1", errors="ignore"), r"/MediaBox\s*\[\s*0\s+0\s+595\.\d+\s+419\.\d+\s*\]")
        from io import BytesIO
        from pypdf import PdfReader
        reader = PdfReader(BytesIO(resp.content))
        self.assertEqual(len(reader.pages), 1)
        pdf_text = reader.pages[0].extract_text() or ""
        for expected in (
            "CENTER FOLD LINE",
            "MEMBER INFORMATION & CREDENTIALS",
            "BARCODE, VERIFICATION QR & RULES",
            "MEMBERSHIP VERIFICATION & INSTRUCTIONS",
            "Verification QR",
            "Member Photo",
            "ISSUED DATE",
            "JOINED DATE",
            "AREA CLASSIFICATION",
            "GOVERNMENT ID TYPE",
            "GOVERNMENT ID NUMBER",
            "REGISTERED ADDRESS",
            "Authorized Librarian",
            "OFFICIAL",
            "LIBRARY SEAL",
        ):
            self.assertIn(expected, pdf_text)

        # Verify Side A (Outside Front & Back Cover) PDF + Duplex + 3mm Bleed PDF
        out_resp = self.client.get(reverse("members:member_id_card", args=[stu.pk]) + "?card_type=paper&side=outside")
        self.assertEqual(out_resp.status_code, 200)
        out_reader = PdfReader(BytesIO(out_resp.content))
        self.assertEqual(len(out_reader.pages), 1)
        out_text = out_reader.pages[0].extract_text() or ""
        self.assertIn("OFFICIAL LIBRARY CREDENTIAL", out_text)
        self.assertIn("LIBRARY MEMBERSHIP CARD", out_text)
        self.assertIn("Powered by Dooars Granthika", out_text)
        self.assertIn("Developed by Dooars Prajukti", out_text)

        duplex_resp = self.client.get(reverse("members:member_id_card", args=[stu.pk]) + "?card_type=paper&side=duplex")
        self.assertEqual(duplex_resp.status_code, 200)
        duplex_reader = PdfReader(BytesIO(duplex_resp.content))
        self.assertEqual(len(duplex_reader.pages), 2)

        bleed_resp = self.client.get(reverse("members:member_id_card", args=[stu.pk]) + "?card_type=paper&side=outside&bleed=1")
        self.assertEqual(bleed_resp.status_code, 200)
        bleed_reader = PdfReader(BytesIO(bleed_resp.content))
        self.assertAlmostEqual(float(bleed_reader.pages[0].mediabox.width), 612.28, delta=1)
        self.assertAlmostEqual(float(bleed_reader.pages[0].mediabox.height), 436.54, delta=1)

        # Verify Admin Complete Preview Studio renders all preview panels & mockup
        studio_resp = self.client.get(reverse("members:member_id_card_preview", args=[stu.pk]))
        self.assertEqual(studio_resp.status_code, 200)
        self.assertContains(studio_resp, "Folded Final Card Mockup")
        self.assertContains(studio_resp, "Side A &mdash; Outside Design")
        self.assertContains(studio_resp, "Side B &mdash; Inside Design")

        portal_user, _, _ = provision_portal_account(stu, library=self.library, send_email=False)
        self.client.force_login(portal_user)
        p_page = self.client.get(reverse("portal:id_card"))
        self.assertEqual(p_page.status_code, 200)
        self.assertContains(p_page, "Folded Final Card Mockup")
        self.assertContains(p_page, "View Digital Card (PNG)")
        self.assertContains(p_page, "Download Digital Card (PNG)")

        # Portal default download returns Digital Card PNG; Paper PDF requires ?card_type=paper
        p_default = self.client.get(reverse("portal:id_card_download"))
        self.assertEqual(p_default.status_code, 200)
        self.assertEqual(p_default["Content-Type"], "image/png")
        self.assertIn("membership_card_Digital_", p_default.get("Content-Disposition", ""))

        p_resp = self.client.get(reverse("portal:id_card_download") + "?card_type=paper")
        self.assertEqual(p_resp.status_code, 200)
        self.assertTrue(p_resp.content.startswith(b"%PDF"))
        self.assertIn("membership_card_A5_", p_resp.get("Content-Disposition", ""))
        self.assertRegex(p_resp.content.decode("latin1", errors="ignore"), r"/MediaBox\s*\[\s*0\s+0\s+595\.\d+\s+419\.\d+\s*\]")
        p_duplex = self.client.get(reverse("portal:id_card_download") + "?card_type=paper&side=duplex")
        self.assertEqual(p_duplex.status_code, 200)
        self.assertEqual(len(PdfReader(BytesIO(p_duplex.content)).pages), 2)

    def test_onboarding_emails_include_confirmation_login_id_and_a5_card_for_all_roles(self):
        from io import BytesIO
        from django.core import mail
        from pypdf import PdfReader
        from members.models import Course, Department

        dept = Department.objects.create(owner=self.owner, name="Computer Science")
        course = Course.objects.create(owner=self.owner, name="B.Tech")
        self.library.institute_type = "college_library"
        self.library.save(update_fields=["institute_type", "updated_at"])

        mail.outbox.clear()
        resp_stu = self.client.post(
            reverse("members:member_add"),
            {
                "role": "student",
                "first_name": "Aarav",
                "last_name": "Das",
                "email": "aarav.stu@example.com",
                "phone": "9876543001",
                "date_of_birth": "2004-06-15",
                "gender": "M",
                "department": str(dept.pk),
                "course": str(course.pk),
                "roll_number": "CS101",
                "admission_year": "2024",
                "status": "active",
            },
        )
        self.assertEqual(resp_stu.status_code, 302)
        stu = Member.objects.get(owner=self.owner, email="aarav.stu@example.com")

        resp_tea = self.client.post(
            reverse("members:member_add"),
            {
                "role": "teacher",
                "first_name": "Meera",
                "last_name": "Sen",
                "email": "meera.tea@example.com",
                "phone": "9876543002",
                "date_of_birth": "1985-03-20",
                "gender": "F",
                "department": str(dept.pk),
                "specialization": "Assistant Professor",
                "status": "active",
            },
        )
        self.assertEqual(resp_tea.status_code, 302)
        tea = Member.objects.get(owner=self.owner, email="meera.tea@example.com")

        from django.core.files.uploadedfile import SimpleUploadedFile

        self.library.institute_type = "public_library"
        self.library.save(update_fields=["institute_type", "updated_at"])
        id_pdf = SimpleUploadedFile("govt_id.pdf", b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF", content_type="application/pdf")
        resp_gen = self.client.post(
            reverse("members:member_add"),
            {
                "role": "general",
                "first_name": "Kunal",
                "last_name": "Roy",
                "email": "kunal.gen@example.com",
                "phone": "9876543003",
                "date_of_birth": "1995-11-10",
                "gender": "M",
                "area_type": "urban",
                "govt_id_type": "aadhaar",
                "roll_number": "1234-5678-9012",
                "govt_id_upload": id_pdf,
                "occupation": "Writer",
                "status": "active",
            },
        )
        self.assertEqual(resp_gen.status_code, 302)
        gen = Member.objects.get(owner=self.owner, email="kunal.gen@example.com")

        from PIL import Image as PILImage
        self.assertEqual(len(mail.outbox), 3)
        for member_obj, email_msg in zip((stu, tea, gen), mail.outbox):
            self.assertEqual(email_msg.to, [member_obj.email])
            self.assertIn(member_obj.member_id, email_msg.body)
            self.assertIn("OTP", email_msg.body)
            self.assertEqual(len(email_msg.attachments), 1)
            att_name, att_bytes, att_mime = email_msg.attachments[0]
            self.assertEqual(att_mime, "image/png")
            self.assertEqual(att_name, f"membership_card_Digital_{member_obj.member_id}.png")
            self.assertTrue(att_bytes.startswith(b"\x89PNG"))
            with PILImage.open(BytesIO(att_bytes)) as card_im:
                self.assertEqual(card_im.size, (1400, 920))

    def test_general_member_add_requires_government_id_fields(self):
        self.library.institute_type = "public_library"
        self.library.save(update_fields=["institute_type", "updated_at"])

        get_resp = self.client.get(reverse("members:member_add"))
        self.assertEqual(get_resp.status_code, 200)
        html = get_resp.content.decode("utf-8")
        self.assertIn('<label for="rollNumber" id="roll-label" class="required">Government ID Number</label>', html)
        self.assertIn('<label for="govtIdType" class="required">Government ID Type</label>', html)
        self.assertIn('<label for="govtIdUpload" class="required">Government ID Card Photo / PDF</label>', html)

        post_resp = self.client.post(
            reverse("members:member_add"),
            {
                "role": "general",
                "first_name": "Missing",
                "last_name": "IdUser",
                "email": "missing.id@example.com",
                "phone": "9876543999",
                "date_of_birth": "1995-11-10",
                "gender": "M",
                "area_type": "urban",
                "status": "active",
            },
        )
        self.assertEqual(post_resp.status_code, 200)
        self.assertFalse(Member.objects.filter(owner=self.owner, email="missing.id@example.com").exists())
        err_html = post_resp.content.decode("utf-8")
        self.assertIn("Please select a Government ID Type.", err_html)
        self.assertIn("Please enter the Government ID Number.", err_html)
        self.assertIn("Please upload a Government ID Card Photo or PDF.", err_html)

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
        imported = Member.objects.get(owner=self.owner, email="ankit.bulk@example.com")
        from django.core import mail
        matching = [m for m in mail.outbox if imported.email in m.to]
        self.assertEqual(len(matching), 1)
        self.assertIn(imported.member_id, matching[0].body)
        self.assertEqual(len(matching[0].attachments), 1)
        self.assertTrue(matching[0].attachments[0][0].startswith("membership_card_Digital_"))
        self.assertEqual(matching[0].attachments[0][2], "image/png")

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
        # Corrupt photo falls back cleanly on Digital PNG, Paper A5 PDF, and PVC PDF
        id_resp = self.client.get(reverse("members:member_id_card", args=[stu.pk]))
        self.assertEqual(id_resp.status_code, 200)
        self.assertTrue(id_resp.content.startswith(b"\x89PNG"))
        paper_resp = self.client.get(reverse("members:member_id_card", args=[stu.pk]) + "?card_type=paper")
        self.assertEqual(paper_resp.status_code, 200)
        self.assertTrue(paper_resp.content.startswith(b"%PDF"))
        pvc_resp = self.client.get(reverse("members:member_id_card", args=[stu.pk]) + "?card_type=pvc")
        self.assertEqual(pvc_resp.status_code, 200)
        self.assertTrue(pvc_resp.content.startswith(b"%PDF"))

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

    def test_modernized_member_pages_render_for_public_and_institution_libraries(self):
        gen = Member.objects.create(
            owner=self.owner, role="general", member_id="DGDOOME12267777",
            first_name="Kunal", last_name="Das", email="kunal.ui@example.com",
            phone="9876543777", date_of_birth=date(1998, 2, 10), gender="M",
            govt_id_type="passport", roll_number="PASS-1234",
            govt_id_document=b"%PDF-1.4\n%fake", govt_id_document_mime="application/pdf",
            govt_id_document_name="id_card_DG.pdf",
        )
        # Non-academic / Public Library view: hides academic filters, shows Occupation & Validity
        self.library.institute_type = "public_library"
        self.library.save(update_fields=["institute_type", "updated_at"])

        for route in (
            reverse("members:member_registrations"),
            reverse("members:members_active"),
            reverse("members:members_inactive"),
            reverse("members:member_import_bulk"),
            reverse("members:clearance_check"),
            reverse("members:member_detail", args=[gen.pk]),
        ):
            r = self.client.get(route)
            self.assertEqual(r.status_code, 200, f"{route} failed for public library")

        active_resp = self.client.get(reverse("members:members_active"))
        self.assertContains(active_resp, "Occupation &amp; Govt. ID")
        self.assertNotContains(active_resp, "All Departments")

        detail_resp = self.client.get(reverse("members:member_detail", args=[gen.pk]))
        self.assertContains(detail_resp, "detail-row--stacked")
        self.assertContains(detail_resp, "id_card_DG.pdf")

        # Institution view: shows academic filters & Pass Out card
        self.library.institute_type = "college_library"
        self.library.save(update_fields=["institute_type", "updated_at"])
        inst_active = self.client.get(reverse("members:members_active"))
        self.assertContains(inst_active, "All Departments")
        inst_clr = self.client.get(reverse("members:clearance_check"))
        self.assertContains(inst_clr, "Pass Out Members")


@override_settings(SECURE_SSL_REDIRECT=False)
class MembershipCardFormatTests(TestCase):
    def setUp(self):
        from accounts.models import Library

        User = get_user_model()
        self.owner = User.objects.create_user("card_owner", password="test-pass")
        self.library = Library.objects.create(
            user=self.owner,
            library_name="APD Dist. Library",
            institute_name="APD Dist. Library",
            institute_type="government_urban",
            institute_email="apd.cards@example.com",
            phone_number="9876543210",
            address="Station Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.library.rules.is_setup_complete = True
        self.library.rules.save()
        self.member = Member.objects.create(
            owner=self.owner,
            role="general",
            member_id="DGAPDMEM12266638",
            first_name="Ashim",
            last_name="Bakshi",
            email="ashim.card@example.com",
            phone="9876543210",
            date_of_birth=date(1995, 4, 12),
            gender="M",
            status="active",
        )
        self.client.force_login(self.owner)

    def test_three_card_features_exist_and_generate_all_pdf_formats(self):
        from io import BytesIO
        from pypdf import PdfReader
        from subscriptions.models import Feature

        for key in ("card_paper", "card_pvc", "card_digital"):
            self.assertTrue(Feature.objects.filter(key=key).exists(), f"Missing feature {key}")

        # Paper (A5 Landscape Foldable)
        r_paper = self.client.get(reverse("members:member_id_card", args=[self.member.pk]) + "?card_type=paper&side=duplex")
        self.assertEqual(r_paper.status_code, 200)
        paper_pdf = PdfReader(BytesIO(r_paper.content))
        self.assertEqual(len(paper_pdf.pages), 2)
        self.assertAlmostEqual(float(paper_pdf.pages[0].mediabox.width), 595.28, delta=1)
        self.assertAlmostEqual(float(paper_pdf.pages[0].mediabox.height), 419.53, delta=1)

        # PVC (CR80 85.6 x 53.98 mm, BOTH PDF & PNG, no extra pages)
        from PIL import Image as PILImage
        r_pvc_front = self.client.get(reverse("members:member_id_card", args=[self.member.pk]) + "?card_type=pvc&side=front")
        self.assertEqual(r_pvc_front.status_code, 200)
        front_pdf = PdfReader(BytesIO(r_pvc_front.content))
        self.assertEqual(len(front_pdf.pages), 1)
        self.assertAlmostEqual(float(front_pdf.pages[0].mediabox.width), 242.65, delta=1)
        self.assertAlmostEqual(float(front_pdf.pages[0].mediabox.height), 153.01, delta=1)

        r_pvc_back = self.client.get(reverse("members:member_id_card", args=[self.member.pk]) + "?card_type=pvc&side=back")
        self.assertEqual(r_pvc_back.status_code, 200)
        self.assertEqual(len(PdfReader(BytesIO(r_pvc_back.content)).pages), 1)

        r_pvc_duplex = self.client.get(reverse("members:member_id_card", args=[self.member.pk]) + "?card_type=pvc&side=duplex")
        self.assertEqual(r_pvc_duplex.status_code, 200)
        self.assertEqual(len(PdfReader(BytesIO(r_pvc_duplex.content)).pages), 2)

        r_pvc_png = self.client.get(reverse("members:member_id_card", args=[self.member.pk]) + "?card_type=pvc&side=front&format=png")
        self.assertEqual(r_pvc_png.status_code, 200)
        self.assertEqual(r_pvc_png["Content-Type"], "image/png")
        with PILImage.open(BytesIO(r_pvc_png.content)) as pvc_im:
            self.assertEqual(pvc_im.size, (1012, 638))

        # Digital (Single-sided PNG ONLY — PDF rejected, inline view supported)
        r_dig = self.client.get(reverse("members:member_id_card", args=[self.member.pk]) + "?card_type=digital")
        self.assertEqual(r_dig.status_code, 200)
        self.assertEqual(r_dig["Content-Type"], "image/png")
        self.assertIn("attachment;", r_dig.get("Content-Disposition", ""))
        self.assertTrue(r_dig.content.startswith(b"\x89PNG"))
        with PILImage.open(BytesIO(r_dig.content)) as dig_im:
            self.assertEqual(dig_im.size, (1400, 920))

        r_dig_view = self.client.get(reverse("members:member_id_card", args=[self.member.pk]) + "?card_type=digital&disposition=inline")
        self.assertEqual(r_dig_view.status_code, 200)
        self.assertIn("inline;", r_dig_view.get("Content-Disposition", ""))

        # Strict format enforcement: Digital PDF = 403, Paper PNG = 403
        self.assertEqual(self.client.get(reverse("members:member_id_card", args=[self.member.pk]) + "?card_type=digital&format=pdf").status_code, 403)
        self.assertEqual(self.client.get(reverse("members:member_id_card", args=[self.member.pk]) + "?card_type=paper&format=png").status_code, 403)

        # Studio preview contains all 3 tabs with Digital default first
        preview_resp = self.client.get(reverse("members:member_id_card_preview", args=[self.member.pk]))
        self.assertEqual(preview_resp.status_code, 200)
        self.assertContains(preview_resp, "Digital Card (PNG)")
        self.assertContains(preview_resp, "PVC Card (CR80 PDF &amp; PNG)")
        self.assertContains(preview_resp, "Normal Paper Card (A5 PDF)")
        self.assertContains(preview_resp, ".dg-pvc-photo img { width: 100%; height: 100%; object-fit: contain;")
        self.assertContains(preview_resp, ".dg-digital-photo img { width: 100%; height: 100%; object-fit: contain;")

    def test_settings_toggles_and_subscription_plan_control_card_formats(self):
        from decimal import Decimal
        from portal.services import provision_portal_account
        from subscriptions.models import Feature, Plan, PlanEntitlement, Subscription

        # 1. Subscription Plan allows ONLY Paper and Digital (not PVC)
        plan = Plan.objects.create(
            name="Standard Card Plan",
            slug="std-card-plan",
            tier=Plan.TIER_BASIC,
            price=Decimal("199.00"),
            is_active=True,
            is_draft=False,
            duration_days=30,
            allow_member_portal=True,
            feature_catalog_managed=True,
        )
        for key in (
            "member_portal",
            "member_dashboard",
            "book_list",
            "book_add",
            "barcode_generation",
            "card_paper",
            "card_digital",
        ):
            feat = Feature.objects.filter(key=key).first()
            if feat:
                PlanEntitlement.objects.create(plan=plan, feature=feat, is_enabled=True)
        PlanEntitlement.objects.create(
            plan=plan,
            feature=Feature.objects.get(key="card_pvc"),
            is_enabled=False,
        )
        Subscription.objects.create(
            library=self.library,
            plan=plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )

        # Admin tries to enable PVC via Settings POST -> blocked by subscription plan
        self.client.post(
            reverse("accounts:settings"),
            {
                "form_type": "members",
                "member_borrow_limit": "3",
                "membership_validity_days": "365",
                "enable_member_id_download": "on",
                "enable_paper_card": "on",
                "enable_pvc_card": "on",
                "enable_digital_card": "",
            },
        )
        cfg = self.library.member_settings
        cfg.refresh_from_db()
        self.assertTrue(cfg.enable_paper_card)
        self.assertFalse(cfg.enable_pvc_card)
        self.assertFalse(cfg.enable_digital_card)

        # Admin PVC download rejected (403); Digital rejected (403); Paper allowed (200)
        self.assertEqual(
            self.client.get(reverse("members:member_id_card", args=[self.member.pk]) + "?card_type=pvc").status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse("members:member_id_card", args=[self.member.pk]) + "?card_type=digital").status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse("members:member_id_card", args=[self.member.pk]) + "?card_type=paper").status_code,
            200,
        )

        # Enable Digital Card toggle in Settings -> now allowed in both Admin & Portal
        self.client.post(
            reverse("accounts:settings"),
            {
                "form_type": "members",
                "member_borrow_limit": "3",
                "membership_validity_days": "365",
                "enable_member_id_download": "on",
                "enable_paper_card": "on",
                "enable_digital_card": "on",
            },
        )
        cfg.refresh_from_db()
        self.assertTrue(cfg.enable_digital_card)

        portal_user, _, _ = provision_portal_account(self.member, library=self.library, send_email=False)
        self.client.force_login(portal_user)
        self.assertEqual(self.client.get(reverse("portal:id_card_download") + "?card_type=digital").status_code, 200)
        self.assertEqual(self.client.get(reverse("portal:id_card_download") + "?card_type=pvc").status_code, 403)


@override_settings(SECURE_SSL_REDIRECT=False)
class SchoolVsCollegeStudentFormTests(TestCase):
    def setUp(self):
        from accounts.models import Library

        User = get_user_model()
        self.school_owner = User.objects.create_user("school_adm", password="test-pass")
        self.school_lib = Library.objects.create(
            user=self.school_owner,
            library_name="APD High School Library",
            institute_name="APD High School",
            institute_type="school_library",
            institute_email="school@example.test",
            phone_number="9876500001",
            address="School Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.school_lib.rules.is_setup_complete = True
        self.school_lib.rules.save()

        self.college_owner = User.objects.create_user("college_adm", password="test-pass")
        self.college_lib = Library.objects.create(
            user=self.college_owner,
            library_name="APD College Library",
            institute_name="APD College",
            institute_type="college_library",
            institute_email="college@example.test",
            phone_number="9876500002",
            address="College Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.college_lib.rules.is_setup_complete = True
        self.college_lib.rules.save()

    def test_school_student_form_uses_class_without_department_or_semester_and_shows_stars(self):
        self.client.force_login(self.school_owner)
        get_resp = self.client.get(reverse("members:member_add"))
        self.assertEqual(get_resp.status_code, 200)
        html = get_resp.content.decode("utf-8")
        self.assertIn('data-is-school="true"', html)
        self.assertIn('Class <span class="star">*</span>', html)
        self.assertIn('<label for="rollNumber" id="roll-label" class="required">Roll Number</label>', html)
        self.assertIn('<label for="admissionYear" id="admission-label" class="required">Admission Year</label>', html)
        self.assertNotIn('id="soc-semester-wrapper"', html)

        # Missing Class fails with school-specific message (and does not require Department)
        err_resp = self.client.post(
            reverse("members:member_add"),
            {
                "role": "student",
                "first_name": "Arjun",
                "last_name": "Roy",
                "email": "arjun.school@example.test",
                "phone": "9876511100",
                "date_of_birth": "2012-03-15",
                "gender": "M",
                "roll_number": "12",
                "admission_year": "2025",
                "status": "active",
            },
        )
        self.assertEqual(err_resp.status_code, 200)
        self.assertContains(err_resp, "Please select or enter a class.")

        # Submitting Class without Department/Semester succeeds cleanly
        ok_resp = self.client.post(
            reverse("members:member_add"),
            {
                "role": "student",
                "first_name": "Arjun",
                "last_name": "Roy",
                "email": "arjun.school@example.test",
                "phone": "9876511100",
                "date_of_birth": "2012-03-15",
                "gender": "M",
                "new_course": "Class X",
                "roll_number": "12",
                "admission_year": "2025",
                "specialization": "Section A",
                "status": "active",
            },
        )
        self.assertEqual(ok_resp.status_code, 302)
        stu = Member.objects.get(owner=self.school_owner, email="arjun.school@example.test")
        self.assertIsNone(stu.department)
        self.assertIsNone(stu.semester)
        self.assertEqual(stu.course.name, "Class X")

        edit_resp = self.client.get(reverse("members:member_edit", args=[stu.pk]))
        self.assertEqual(edit_resp.status_code, 200)
        edit_html = edit_resp.content.decode("utf-8")
        self.assertIn('Class <span class="star">*</span>', edit_html)
        self.assertIn('<label for="rollNumber" id="roll-label" class="required">Roll Number</label>', edit_html)
        self.assertIn('<label for="admissionYear" id="admission-label" class="required">Admission Year</label>', edit_html)
        self.assertNotIn('id="soc-semester-wrapper"', edit_html)

    def test_college_student_form_requires_department_and_course_with_required_stars(self):
        self.client.force_login(self.college_owner)
        get_resp = self.client.get(reverse("members:member_add"))
        self.assertEqual(get_resp.status_code, 200)
        html = get_resp.content.decode("utf-8")
        self.assertIn('data-is-school="false"', html)
        self.assertIn('Department <span class="star" id="dept-star">*</span>', html)
        self.assertIn('Course <span class="star">*</span>', html)
        self.assertIn('id="soc-semester-wrapper"', html)
        self.assertIn('<label for="rollNumber" id="roll-label" class="required">Roll Number</label>', html)
        self.assertIn('<label for="admissionYear" id="admission-label" class="required">Admission Year</label>', html)

        # College student missing Department -> rejected cleanly
        err_resp = self.client.post(
            reverse("members:member_add"),
            {
                "role": "student",
                "first_name": "Priya",
                "last_name": "Das",
                "email": "priya.college@example.test",
                "phone": "9876511101",
                "date_of_birth": "2005-07-10",
                "gender": "F",
                "new_course": "B.Sc. Honours",
                "roll_number": "CS01",
                "admission_year": "2024",
                "status": "active",
            },
        )
        self.assertEqual(err_resp.status_code, 200)
        self.assertContains(err_resp, "Please select or enter a department.")

        ok_resp = self.client.post(
            reverse("members:member_add"),
            {
                "role": "student",
                "first_name": "Priya",
                "last_name": "Das",
                "email": "priya.college@example.test",
                "phone": "9876511101",
                "date_of_birth": "2005-07-10",
                "gender": "F",
                "new_department": "Physics",
                "new_course": "B.Sc. Honours",
                "new_semester": "Semester 1",
                "roll_number": "PHY01",
                "admission_year": "2024",
                "status": "active",
            },
        )
        self.assertEqual(ok_resp.status_code, 302)
        stu = Member.objects.get(owner=self.college_owner, email="priya.college@example.test")
        edit_resp = self.client.get(reverse("members:member_edit", args=[stu.pk]))
        self.assertEqual(edit_resp.status_code, 200)
        edit_html = edit_resp.content.decode("utf-8")
        self.assertIn('Department <span class="star" id="dept-star">*</span>', edit_html)
        self.assertIn('Course <span class="star">*</span>', edit_html)
        self.assertIn('id="soc-semester-wrapper"', edit_html)
