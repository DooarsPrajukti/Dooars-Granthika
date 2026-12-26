import io
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone as datetime_timezone
from threading import Barrier
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import close_old_connections
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from PIL import Image

from accounts.models import Library
from members.application_service import approve_member_application
from members.models import Course, Department, Member, MemberApplication, MemberApplicationStatusHistory, encrypt_application_identity_document
from subscriptions.models import Plan, Subscription


_png_buffer = io.BytesIO()
Image.new("RGB", (2, 2), "white").save(_png_buffer, format="PNG")
PNG = _png_buffer.getvalue()


@override_settings(SECURE_SSL_REDIRECT=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class MemberApplicationRegistrationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(username="app_library", email="admin@example.com", password="secret")
        self.library = Library.objects.create(
            user=self.owner, library_name="Application Library", institute_type="public_library",
            institute_name="Application Institute", institute_email="admin@example.com",
            address="Main Road", district="Alipurduar", state="West Bengal", country="India",
        )
        self.library.rules.is_setup_complete = True
        self.library.rules.save(update_fields=["is_setup_complete"])
        self.plan = Plan.objects.create(
            name="Basic", slug="basic", tier=Plan.TIER_BASIC,
            is_active=True, is_draft=False,
            max_members=1, max_books=10, max_book_copies=20,
        )
        Subscription.objects.create(
            library=self.library, plan=self.plan, status=Subscription.STATUS_ACTIVE,
            start_date=date.today(), expiry_date=date.today(),
        )
        self.department = Department.objects.create(owner=self.owner, name="Science", code="SCI")
        self.course = Course.objects.create(owner=self.owner, name="Class 10", code="C10")
        self.other_owner = User.objects.create_user(username="other_library", email="other@example.com", password="secret")
        self.other_library = Library.objects.create(
            user=self.other_owner, library_name="Other Library", institute_type="Institution",
            institute_name="Other Institute", institute_email="other@example.com",
            address="Other Road", district="Jalpaiguri", state="West Bengal", country="India",
        )
        self.other_library.rules.is_setup_complete = True
        self.other_library.rules.save(update_fields=["is_setup_complete"])
        Subscription.objects.create(
            library=self.other_library, plan=self.plan, status=Subscription.STATUS_ACTIVE,
            start_date=date.today(), expiry_date=date.today() + timedelta(days=30),
        )

    def _files(self):
        return {
            "photo": SimpleUploadedFile("photo.png", PNG, content_type="image/png"),
            "identity_document": SimpleUploadedFile("masked-id.pdf", b"%PDF-1.4\nmasked id\n%%EOF", content_type="application/pdf"),
        }

    def _post(self, category="general", **overrides):
        data = {
            "category": category, "full_name": "Riya Sen", "date_of_birth": "2005-05-14",
            "phone": "9876500001", "email": "riya@example.com", "id_type": "aadhaar",
            "identity_consent": "on",
        }
        if category in {"student", "teacher"}:
            data.update({"department": str(self.department.pk), "class_course": str(self.course.pk)})
        data.update(overrides)
        with patch("members.application_views._send_application_update", return_value=True):
            return self.client.post(reverse("members:application_register", args=[self.library.library_code]), data={**data, **self._files()})

    def test_general_library_self_registration_creates_only_general_member_application(self):
        response = self._post("general")
        self.assertContains(response, "Application submitted")
        application = MemberApplication.objects.get(email="riya@example.com")
        self.assertEqual(application.category, "general")
        self.assertIsNone(application.member_id)
        self.assertIsNone(application.department_id)
        self.assertIsNone(application.class_course_id)

    def test_full_plan_accepts_application_into_waiting_list_and_approval_rechecks_capacity(self):
        current = Member.objects.create(
            owner=self.owner, role="general", first_name="Current", last_name="Member",
            email="current@example.com", phone="9876500002", date_of_birth=date(1990, 1, 1),
            status="active",
        )
        response = self._post("general", email="waiting@example.com")
        self.assertContains(response, "waiting list")
        application = MemberApplication.objects.get(email="waiting@example.com")
        self.assertEqual(application.status, MemberApplication.STATUS_WAITING_LIST)
        with self.assertRaisesMessage(ValueError, "Member limit reached"):
            approve_member_application(application, actor=self.owner)
        self.assertEqual(Member.objects.filter(owner=self.owner, status="active").count(), 1)

        current.status = "inactive"
        current.save(update_fields=["status"])
        approved, created = approve_member_application(application, actor=self.owner)
        self.assertTrue(created)
        self.assertEqual(approved.status, "active")
        self.assertEqual(Member.objects.filter(owner=self.owner, status="active").count(), 1)

    def test_public_self_registration_rejects_student_and_teacher_categories(self):
        for category in ("student", "teacher"):
            response = self._post(category)
            self.assertContains(response, "Students and Teachers are registered by institutional staff.")
        self.assertEqual(MemberApplication.objects.count(), 0)

    def test_institutional_library_cannot_be_opened_for_self_registration(self):
        response = self.client.get(reverse("members:application_register", args=[self.other_library.library_code]))
        self.assertRedirects(response, reverse("members:application_directory"))
        post_response = self._post_for_library(self.other_library.library_code, "general")
        self.assertRedirects(post_response, reverse("members:application_directory"))
        directory = self.client.get(reverse("members:application_directory"))
        self.assertContains(directory, "Application Library")
        self.assertNotContains(directory, "Other Library")

    def _post_for_library(self, library_code, category):
        with patch("members.application_views._send_application_update", return_value=True):
            return self.client.post(
                reverse("members:application_register", args=[library_code]),
                data={"category": category, "full_name": "Riya Sen", "email": "institution@example.com", **self._files()},
            )

    def test_government_id_and_profile_photo_are_mandatory(self):
        data = {"category": "general", "full_name": "Riya Sen", "date_of_birth": "2005-05-14", "phone": "9876500001", "email": "riya@example.com", "id_type": "aadhaar", "identity_consent": "on"}
        response = self.client.post(reverse("members:application_register", args=[self.library.library_code]), data)
        self.assertContains(response, "No image file provided.")
        self.assertContains(response, "Upload one government-issued identity document.")
        self.assertEqual(MemberApplication.objects.count(), 0)

    def test_application_number_is_random_unique_and_identity_is_encrypted(self):
        response = self._post("general")
        self.assertContains(response, "Copy application number")
        application = MemberApplication.objects.get()
        self.assertRegex(application.application_number, r"^DG-\d{4}-[A-F0-9]{6}$")
        self.assertNotEqual(bytes(application.identity_document), b"%PDF-1.4\nmasked id\n%%EOF")
        self.assertEqual(MemberApplicationStatusHistory.objects.filter(application=application).count(), 1)
        self.assertIsNone(application.department_id)
        self.assertIsNone(application.class_course_id)

    def test_duplicate_email_application_is_rejected(self):
        self._post("general")
        response = self._post("general")
        self.assertContains(response, "already exists in this institution")
        self.assertEqual(MemberApplication.objects.filter(email="riya@example.com").count(), 1)

    def test_tracking_uses_application_number_and_registered_phone_without_otp(self):
        application = MemberApplication.objects.create(
            library=self.library, category="general", first_name="Riya", last_name="Sen", email="track@example.com",
            phone="9876500001", date_of_birth=date(2005, 5, 14), photo=PNG, id_type="aadhaar",
            identity_document=encrypt_application_identity_document(b"private"), identity_document_mime_type="application/pdf",
            identity_document_name="id.pdf", identity_consent=True,
        )
        response = self.client.post(reverse("members:application_tracking"), {
            "application_number": application.application_number,
            "phone": application.phone,
        })
        self.assertRedirects(response, reverse("members:application_tracking_dashboard"))
        response = self.client.get(reverse("members:application_tracking_dashboard"))
        self.assertContains(response, application.application_number)
        self.assertNotContains(response, "private")

    def test_admin_tenant_isolation_and_approval_are_idempotent(self):
        application = MemberApplication.objects.create(
            library=self.library, category="general", first_name="Riya", last_name="Sen", email="approve@example.com",
            phone="9876500001", date_of_birth=date(2005, 5, 14), photo=PNG, id_type="aadhaar",
            identity_document=encrypt_application_identity_document(b"private"), identity_document_mime_type="application/pdf",
            identity_document_name="id.pdf", identity_consent=True,
        )
        self.client.force_login(self.other_owner)
        response = self.client.get(reverse("members:member_application_detail", args=[application.pk]))
        self.assertEqual(response.status_code, 404)
        self.client.force_login(self.owner)
        member, created = approve_member_application(application, actor=self.owner)
        again, created_again = approve_member_application(application, actor=self.owner)
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(member.pk, again.pk)
        self.assertFalse(member.user.has_usable_password())
        application.refresh_from_db()
        self.assertEqual(application.status, MemberApplication.STATUS_ACCOUNT_ACTIVATED)
        self.assertEqual(application.status_history.count(), 2)

    def test_rejection_requires_applicant_visible_reason(self):
        application = MemberApplication.objects.create(
            library=self.library, category="general", first_name="Riya", email="reject@example.com", phone="9876500001",
            date_of_birth=date(2005, 5, 14), photo=PNG, id_type="aadhaar", identity_document=b"encrypted",
            identity_document_mime_type="application/pdf", identity_document_name="id.pdf", identity_consent=True,
        )
        self.client.force_login(self.owner)
        response = self.client.post(reverse("members:member_application_action", args=[application.pk]), {"action": "reject", "applicant_remarks": "no"})
        application.refresh_from_db()
        self.assertEqual(application.status, MemberApplication.STATUS_SUBMITTED)
        self.assertRedirects(response, reverse("members:member_application_detail", args=[application.pk]))

    def test_applicant_response_advances_status_and_records_history(self):
        application = MemberApplication.objects.create(
            library=self.library, category="general", first_name="Riya", email="info@example.com", phone="9876500001",
            date_of_birth=date(2005, 5, 14), photo=PNG, id_type="aadhaar", identity_document=b"encrypted",
            identity_document_mime_type="application/pdf", identity_document_name="id.pdf", identity_consent=True,
            status=MemberApplication.STATUS_INFORMATION_REQUIRED, information_request="Please clarify your name.",
        )
        session = self.client.session
        session["member_application_tracking_id"] = application.pk
        session.save()
        with patch("members.application_views._send_application_update", return_value=True):
            response = self.client.post(reverse("members:application_submit_information", args=[application.pk]), {"response": "My full legal name is Riya Sen."})
        application.refresh_from_db()
        self.assertRedirects(response, reverse("members:application_tracking_dashboard"))
        self.assertEqual(application.status, MemberApplication.STATUS_RESPONSE_RECEIVED)
        self.assertEqual(application.status_history.get().applicant_remarks, "Applicant response submitted for review.")

    def test_identity_document_endpoint_is_private_and_access_is_audited(self):
        application = MemberApplication.objects.create(
            library=self.library, category="general", first_name="Riya", email="private@example.com", phone="9876500001",
            date_of_birth=date(2005, 5, 14), photo=PNG, id_type="aadhaar", identity_document=encrypt_application_identity_document(b"private-pdf"),
            identity_document_mime_type="application/pdf", identity_document_name="id.pdf", identity_consent=True,
        )
        self.client.force_login(self.other_owner)
        self.assertEqual(self.client.get(reverse("members:member_application_identity", args=[application.pk])).status_code, 404)
        self.client.force_login(self.owner)
        response = self.client.get(reverse("members:member_application_identity", args=[application.pk]))
        self.assertEqual(response.content, b"private-pdf")
        self.assertEqual(application.document_access_logs.get().accessed_by_id, self.owner.pk)

    def test_administrator_application_list_and_review_pages_render(self):
        application = MemberApplication.objects.create(
            library=self.library, category="general", first_name="Riya", email="render@example.com", phone="9876500001",
            status=MemberApplication.STATUS_ID_VERIFICATION,
            date_of_birth=date(2005, 5, 14), photo=PNG, id_type="aadhaar", identity_document=encrypt_application_identity_document(b"private"),
            identity_document_mime_type="application/pdf", identity_document_name="id.pdf", identity_consent=True,
        )
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("members:member_applications")), application.application_number)
        detail = self.client.get(reverse("members:member_application_detail", args=[application.pk]))
        self.assertContains(detail, "Identity verification")
        self.assertContains(detail, "Request Information")
        self.assertContains(detail, "Request details *")

    def test_request_information_action_saves_visible_message_for_applicant(self):
        application = MemberApplication.objects.create(
            library=self.library, category="general", first_name="Riya", email="request-info@example.com", phone="9876500001", status=MemberApplication.STATUS_ID_VERIFICATION,
            date_of_birth=date(2005, 5, 14), photo=PNG, id_type="aadhaar", identity_document=encrypt_application_identity_document(b"private"),
            identity_document_mime_type="application/pdf", identity_document_name="id.pdf", identity_consent=True,
        )
        self.client.force_login(self.owner)
        with patch("members.application_views._send_application_update", return_value=True):
            response = self.client.post(reverse("members:member_application_action", args=[application.pk]), {
                "action": "request_info", "applicant_remarks": "Please clarify the date of birth on your application.",
            })
        application.refresh_from_db()
        self.assertRedirects(response, reverse("members:member_application_detail", args=[application.pk]))
        self.assertEqual(application.status, MemberApplication.STATUS_INFORMATION_REQUIRED)
        self.assertEqual(application.information_request, "Please clarify the date of birth on your application.")

    def test_approval_activates_passwordless_otp_account(self):
        application = MemberApplication.objects.create(
            library=self.library, category="general", first_name="Riya", email="otp-account@example.com", phone="9876500001", status=MemberApplication.STATUS_DOCUMENT_VERIFICATION,
            date_of_birth=date(2005, 5, 14), photo=PNG, id_type="aadhaar", identity_document=encrypt_application_identity_document(b"private"),
            identity_document_mime_type="application/pdf", identity_document_name="id.pdf", identity_consent=True,
        )
        self.client.force_login(self.owner)
        with patch("members.application_views._send_application_update", return_value=True) as send_update:
            response = self.client.post(reverse("members:member_application_action", args=[application.pk]), {"action": "approve"})
        application.refresh_from_db()
        self.assertRedirects(response, reverse("members:member_application_detail", args=[application.pk]))
        self.assertEqual(application.status, MemberApplication.STATUS_ACCOUNT_ACTIVATED)
        self.assertFalse(application.member.user.has_usable_password())
        self.assertIn("OTP", send_update.call_args.args[2])
        self.assertIn("No password is needed", send_update.call_args.args[2])
        self.assertIn("No password is used", application.member.portal_notifications.get().message)
        profile_url = reverse("members:member_detail", args=[application.member_id])
        detail = self.client.get(reverse("members:member_application_detail", args=[application.pk]))
        self.assertContains(detail, "Open member profile")
        self.assertContains(detail, f'href="{profile_url}"')
        self.assertNotContains(detail, "Approve and activate")
        self.assertNotContains(detail, "Request Information")
        listing = self.client.get(reverse("members:member_applications"))
        self.assertContains(listing, "Approved")
        self.assertContains(listing, f'href="{profile_url}"')
        self.assertNotContains(listing, ">Review</a>")

    def test_application_approval_emails_login_id_and_a5_card_pdf(self):
        from io import BytesIO
        from django.core import mail
        from pypdf import PdfReader

        application = MemberApplication.objects.create(
            library=self.library, category="general", first_name="Riya", last_name="Sen",
            email="card-approval@example.com", phone="9876500001",
            status=MemberApplication.STATUS_DOCUMENT_VERIFICATION,
            date_of_birth=date(2005, 5, 14), photo=PNG, id_type="aadhaar",
            identity_document=encrypt_application_identity_document(b"private"),
            identity_document_mime_type="application/pdf",
            identity_document_name="id.pdf", identity_consent=True,
        )
        self.client.force_login(self.owner)
        mail.outbox.clear()
        response = self.client.post(
            reverse("members:member_application_action", args=[application.pk]),
            {"action": "approve"},
        )
        self.assertRedirects(response, reverse("members:member_application_detail", args=[application.pk]))
        application.refresh_from_db()
        self.assertEqual(len(mail.outbox), 1)
        sent_mail = mail.outbox[0]
        self.assertEqual(sent_mail.to, ["card-approval@example.com"])
        self.assertIn(application.member.member_id, sent_mail.body)
        self.assertIn("OTP", sent_mail.body)
        self.assertEqual(len(sent_mail.attachments), 1)
        att_name, att_bytes, att_mime = sent_mail.attachments[0]
        self.assertEqual(att_mime, "application/pdf")
        self.assertTrue(att_name.startswith(f"membership_card_A5_{application.member.member_id}"))
        reader = PdfReader(BytesIO(att_bytes))
        self.assertEqual(len(reader.pages), 1)
        self.assertAlmostEqual(float(reader.pages[0].mediabox.width), 595.28, delta=1)
        self.assertAlmostEqual(float(reader.pages[0].mediabox.height), 419.53, delta=1)

    def test_application_timestamps_render_in_indian_standard_time(self):
        application = MemberApplication.objects.create(
            library=self.library, category="general", first_name="Riya", email="time@example.com", phone="9876500001",
            date_of_birth=date(2005, 5, 14), photo=PNG, id_type="aadhaar", identity_document=encrypt_application_identity_document(b"private"),
            identity_document_mime_type="application/pdf", identity_document_name="id.pdf", identity_consent=True,
        )
        MemberApplication.objects.filter(pk=application.pk).update(
            submitted_at=datetime(2026, 12, 23, 4, 30, tzinfo=datetime_timezone.utc),
        )
        self.client.force_login(self.owner)
        response = self.client.get(reverse("members:member_application_detail", args=[application.pk]))
        self.assertContains(response, "23 Dec 2026, 10:00 AM")

    def test_role_and_registration_categories_follow_library_type(self):
        from members.forms import parse_member_import_rows

        # 1. Non-institutional library (public_library): ONLY General Member allowed
        self.assertEqual(self.library.allowed_role_codes, ("general",))
        self.client.force_login(self.owner)
        non_inst_apps = self.client.get(reverse("members:member_applications")).content.decode("utf-8")
        self.assertIn('value="general">General Member', non_inst_apps)
        self.assertNotIn('value="student"', non_inst_apps)
        self.assertNotIn('value="teacher"', non_inst_apps)
        self.assertNotIn('name="department"', non_inst_apps)

        non_inst_members = self.client.get(reverse("members:members_list")).content.decode("utf-8")
        self.assertNotIn('value="student"', non_inst_members)
        self.assertNotIn('value="teacher"', non_inst_members)

        non_inst_report = self.client.get(reverse("reports:members")).content.decode("utf-8")
        self.assertIn('value="general"', non_inst_report)
        self.assertNotIn('value="student"', non_inst_report)
        self.assertNotIn('value="teacher"', non_inst_report)

        # Bulk import clamps disallowed roles to general on non-institutional libraries
        csv_non_inst = SimpleUploadedFile(
            "non_inst.csv",
            b"First Name,Last Name,Email,Phone,Date of Birth,Gender,Role\nA,B,noninst1@example.com,9876501111,2000-01-01,M,student\n",
            content_type="text/csv",
        )
        parsed_non_inst = parse_member_import_rows(csv_non_inst, self.owner, default_role="general")
        self.assertEqual(parsed_non_inst[0]["data"]["role"], "general")

        # 2. Institutional library (Institution / college_library): ONLY Student and Teacher allowed
        self.assertEqual(self.other_library.allowed_role_codes, ("student", "teacher"))
        self.client.force_login(self.other_owner)
        inst_apps = self.client.get(reverse("members:member_applications")).content.decode("utf-8")
        self.assertIn('value="student">Student', inst_apps)
        self.assertIn('value="teacher">Teacher', inst_apps)
        self.assertNotIn('value="general"', inst_apps)
        self.assertIn('name="department"', inst_apps)

        inst_members = self.client.get(reverse("members:members_list")).content.decode("utf-8")
        self.assertIn('value="student"', inst_members)
        self.assertIn('value="teacher"', inst_members)
        self.assertNotIn('value="general"', inst_members)

        inst_report = self.client.get(reverse("reports:members")).content.decode("utf-8")
        self.assertIn('value="student"', inst_report)
        self.assertIn('value="teacher"', inst_report)
        self.assertNotIn('value="general"', inst_report)

        # Bulk import clamps general to default institutional role (student)
        csv_inst = SimpleUploadedFile(
            "inst.csv",
            b"First Name,Last Name,Email,Phone,Date of Birth,Gender,Role\nC,D,inst1@example.com,9876502222,2000-01-01,M,general\n",
            content_type="text/csv",
        )
        parsed_inst = parse_member_import_rows(csv_inst, self.other_owner, default_role="student")
        self.assertEqual(parsed_inst[0]["data"]["role"], "student")


class MemberApplicationConcurrentApprovalTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_simultaneous_approvals_cannot_exceed_active_plan_limit(self):
        owner = User.objects.create_user(username="concurrent-owner", email="concurrent@example.com")
        library = Library.objects.create(
            user=owner, library_name="Concurrent Library", institute_type="public_library",
            institute_name="Concurrent", institute_email="concurrent@example.com", address="Main Road",
        )
        plan = Plan.objects.create(name="Basic", slug="basic", tier=Plan.TIER_BASIC, is_active=True, is_draft=False, max_members=1)
        Subscription.objects.create(
            library=library, plan=plan, status=Subscription.STATUS_ACTIVE,
            start_date=date.today(), expiry_date=date.today(),
        )
        apps = [
            MemberApplication.objects.create(
                library=library, category="general", first_name=f"Applicant{i}",
                email=f"parallel{i}@example.com", phone=f"987650000{i}",
                date_of_birth=date(2005, 5, 14), photo=PNG, id_type="aadhaar",
                identity_document=b"encrypted", identity_document_mime_type="application/pdf",
                identity_document_name="id.pdf", identity_consent=True,
            )
            for i in (1, 2)
        ]
        start = Barrier(2)

        def approve(pk):
            close_old_connections()
            try:
                application = MemberApplication.objects.get(pk=pk)
                start.wait(timeout=10)
                try:
                    approve_member_application(application, actor=owner)
                    return True
                except ValueError:
                    return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(approve, [application.pk for application in apps]))
        self.assertEqual(sum(results), 1)
        self.assertEqual(Member.objects.filter(owner=owner, status="active").count(), 1)


class AdmissionFeePaymentAndAutoActivationTests(TestCase):
    def setUp(self):
        from decimal import Decimal
        from accounts.models import MemberSettings

        self.Decimal = Decimal
        self.owner = User.objects.create_user(username="adm-fee-owner", email="admfee@example.com")
        self.library = Library.objects.create(
            user=self.owner,
            library_name="Admission Fee Library",
            institute_type="public_library",
            institute_name="Admission Fee Library",
            institute_email="admfee@example.com",
            address="Station Road",
        )
        self.member_settings, _ = MemberSettings.objects.get_or_create(library=self.library)
        self.plan = Plan.objects.create(
            name="Standard",
            slug="standard-adm-test",
            tier=Plan.TIER_BASIC,
            is_active=True,
            is_draft=False,
            max_members=20,
        )
        Subscription.objects.create(
            library=self.library,
            plan=self.plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today(),
        )

    def _create_verified_application(self, email="applicant@example.test"):
        return MemberApplication.objects.create(
            library=self.library,
            category="general",
            first_name="Arup",
            last_name="Roy",
            email=email,
            phone="9876543210",
            status=MemberApplication.STATUS_DOCUMENT_VERIFICATION,
            date_of_birth=date(2002, 4, 15),
            photo=PNG,
            id_type="aadhaar",
            identity_document=encrypt_application_identity_document(b"id-bytes"),
            identity_document_mime_type="application/pdf",
            identity_document_name="id.pdf",
            identity_consent=True,
        )

    def test_free_admission_hides_payment_buttons_and_shows_activate_now(self):
        self.member_settings.membership_fee = self.Decimal("0.00")
        self.member_settings.save(update_fields=["membership_fee"])
        application = self._create_verified_application("free@example.test")

        self.client.force_login(self.owner)
        detail = self.client.get(reverse("members:member_application_detail", args=[application.pk]), secure=True)
        self.assertContains(detail, "Free Admission")
        self.assertContains(detail, "Activate Now")
        self.assertNotContains(detail, "Make a Payment")
        self.assertNotContains(detail, "Pay Now")

        session = self.client.session
        session["member_application_tracking_id"] = application.pk
        session.save()
        track = self.client.get(reverse("members:application_tracking_dashboard"), secure=True)
        self.assertContains(track, "Free Admission")
        self.assertNotContains(track, "Make a Payment")
        self.assertNotContains(track, "Pay Now")

        res = self.client.post(
            reverse("members:member_application_action", args=[application.pk]),
            {"action": "approve"},
            secure=True,
        )
        self.assertRedirects(res, reverse("members:member_application_detail", args=[application.pk]), fetch_redirect_response=False)
        application.refresh_from_db()
        self.assertEqual(application.status, MemberApplication.STATUS_ACCOUNT_ACTIVATED)
        self.assertIsNotNone(application.member)
        self.assertEqual(application.member.status, "active")

    @override_settings(
        RAZORPAY_KEY_ID="rzp_test_adm123",
        RAZORPAY_KEY_SECRET="adm_secret_123",
        RAZORPAY_TEST_MODE=True,
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_fractional_paid_admission_blocks_manual_activation_and_auto_activates_after_member_payment(self):
        from django.core import mail
        from finance.models import Payment as FinancePayment

        self.member_settings.membership_fee = self.Decimal("0.50")
        self.member_settings.save(update_fields=["membership_fee"])
        application = self._create_verified_application("paid050@example.test")

        self.client.force_login(self.owner)
        detail = self.client.get(reverse("members:member_application_detail", args=[application.pk]), secure=True)
        self.assertNotContains(detail, "Activate Now")
        self.assertContains(detail, "Make a Payment")
        self.assertContains(detail, "Pay Now")

        # Direct manual approval POST must be blocked before payment
        self.client.post(
            reverse("members:member_application_action", args=[application.pk]),
            {"action": "approve"},
            secure=True,
        )
        application.refresh_from_db()
        self.assertIsNone(application.member)
        self.assertEqual(application.status, MemberApplication.STATUS_DOCUMENT_VERIFICATION)

        # Admin enables Member Website Make a Payment
        self.client.post(
            reverse("members:member_application_action", args=[application.pk]),
            {"action": "enable_member_payment"},
            secure=True,
        )
        application.refresh_from_db()
        self.assertEqual(application.status, MemberApplication.STATUS_PAYMENT_PENDING)
        self.assertEqual(application.admission_fee_amount, self.Decimal("0.50"))
        self.assertTrue(application.member_payment_enabled)

        # Applicant opens Member Website and sees Make a Payment
        self.client.logout()
        session = self.client.session
        session["member_application_tracking_id"] = application.pk
        session.save()
        track = self.client.get(reverse("members:application_tracking_dashboard"), secure=True)
        self.assertContains(track, "Make a Payment")

        # Order creation creates Razorpay order for 50 paise
        fake_client = MagicMock()
        fake_client.order.create.return_value = {"id": "order_adm_50p"}
        with patch("razorpay.Client", return_value=fake_client):
            order_res = self.client.post(
                reverse("members:application_member_razorpay_order", args=[application.pk]),
                secure=True,
            )
        self.assertEqual(order_res.status_code, 200)
        self.assertEqual(order_res.json()["amount"], 50)
        self.assertEqual(order_res.json()["order_id"], "order_adm_50p")

        # Failed signature keeps account pending and sets PAY_FAILED
        from finance.razorpay_service import RazorpayVerificationError
        with patch("finance.razorpay_service.verify_and_capture_payment", side_effect=RazorpayVerificationError("Invalid signature")):
            self.client.post(
                reverse("members:application_member_razorpay_verify", args=[application.pk]),
                {
                    "razorpay_order_id": "order_adm_50p",
                    "razorpay_payment_id": "pay_fail_01",
                    "razorpay_signature": "bad_sig",
                },
                secure=True,
            )
        application.refresh_from_db()
        self.assertEqual(application.payment_status, MemberApplication.PAY_FAILED)
        self.assertIsNone(application.member)

        # Valid server-verified Razorpay payment automatically activates member & records transaction once
        mail.outbox.clear()
        with patch("finance.razorpay_service.verify_and_capture_payment", return_value={"id": "pay_ok_50p", "status": "captured"}):
            ok_res = self.client.post(
                reverse("members:application_member_razorpay_verify", args=[application.pk]),
                {
                    "razorpay_order_id": "order_adm_50p",
                    "razorpay_payment_id": "pay_ok_50p",
                    "razorpay_signature": "valid_sig",
                },
                secure=True,
            )
        self.assertRedirects(ok_res, reverse("members:application_tracking_dashboard"), fetch_redirect_response=False)
        application.refresh_from_db()
        self.assertEqual(application.status, MemberApplication.STATUS_ACCOUNT_ACTIVATED)
        self.assertEqual(application.payment_status, MemberApplication.PAY_PAID)
        self.assertEqual(application.transaction_id, "pay_ok_50p")
        self.assertIsNotNone(application.paid_at)
        self.assertIsNotNone(application.member)
        self.assertEqual(application.member.status, "active")
        self.assertEqual(FinancePayment.objects.filter(library=self.library, gateway_payment_id="pay_ok_50p").count(), 1)
        confirm_emails = [m for m in mail.outbox if "Membership Confirmed" in m.subject]
        self.assertEqual(len(confirm_emails), 1)

        # Re-posting verify OR firing duplicate webhook must NOT duplicate Member, FinancePayment, or email
        from finance.razorpay_webhooks import process_razorpay_event
        with patch("finance.razorpay_service.verify_and_capture_payment", return_value={"id": "pay_ok_50p", "status": "captured"}):
            self.client.post(
                reverse("members:application_member_razorpay_verify", args=[application.pk]),
                {
                    "razorpay_order_id": "order_adm_50p",
                    "razorpay_payment_id": "pay_ok_50p",
                    "razorpay_signature": "valid_sig",
                },
                secure=True,
            )
        process_razorpay_event(self.library, "payment.captured", {
            "payload": {"payment": {"entity": {
                "id": "pay_ok_50p",
                "order_id": "order_adm_50p",
                "currency": "INR",
                "amount": 50,
                "status": "captured",
            }}}
        })
        self.assertEqual(Member.objects.filter(owner=self.owner, email="paid050@example.test").count(), 1)
        self.assertEqual(FinancePayment.objects.filter(library=self.library, gateway_payment_id="pay_ok_50p").count(), 1)
        confirm_emails_after = [m for m in mail.outbox if "Membership Confirmed" in m.subject]
        self.assertEqual(len(confirm_emails_after), 1)

    @override_settings(
        RAZORPAY_KEY_ID="rzp_test_adm123",
        RAZORPAY_KEY_SECRET="adm_secret_123",
        RAZORPAY_TEST_MODE=True,
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_admin_pay_now_and_webhook_only_activation(self):
        from django.core import mail
        from finance.models import Payment as FinancePayment
        from finance.razorpay_webhooks import process_razorpay_event

        self.member_settings.membership_fee = self.Decimal("1.00")
        self.member_settings.save(update_fields=["membership_fee"])
        application = self._create_verified_application("webhook1rs@example.test")

        self.client.force_login(self.owner)
        fake_client = MagicMock()
        fake_client.order.create.return_value = {"id": "order_adm_100p"}
        with patch("razorpay.Client", return_value=fake_client):
            order_res = self.client.post(
                reverse("members:application_admin_razorpay_order", args=[application.pk]),
                secure=True,
            )
        self.assertEqual(order_res.status_code, 200)
        self.assertEqual(order_res.json()["amount"], 100)

        # Even if browser never returns, signed Razorpay webhook auto-activates account
        mail.outbox.clear()
        matched = process_razorpay_event(self.library, "payment.captured", {
            "payload": {"payment": {"entity": {
                "id": "pay_wh_100p",
                "order_id": "order_adm_100p",
                "currency": "INR",
                "amount": 100,
                "status": "captured",
            }}}
        })
        self.assertTrue(matched)
        application.refresh_from_db()
        self.assertEqual(application.status, MemberApplication.STATUS_ACCOUNT_ACTIVATED)
        self.assertEqual(application.payment_status, MemberApplication.PAY_PAID)
        self.assertEqual(application.transaction_id, "pay_wh_100p")
        self.assertIsNotNone(application.member)
        self.assertEqual(FinancePayment.objects.filter(library=self.library, gateway_payment_id="pay_wh_100p").count(), 1)
