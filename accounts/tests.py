import re
from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import Library
from core import email_service
from members.models import Member
from subscriptions.models import Plan, Subscription


def _sync_send_basic_email(subject, plain_message, html_message, recipient):
    email_service._send_email_task(subject, plain_message, html_message, recipient)
    return True


def _extract_otp(mail_message):
    match = re.search(r"\b(\d{6})\b", mail_message.subject)
    if match:
        return match.group(1)
    match = re.search(r"\b(\d{6})\b", mail_message.body)
    return match.group(1) if match else ""


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PasswordlessOTPLibraryAndPortalTests(TestCase):
    def setUp(self):
        self.client = Client()

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_library_otp_registration_and_login_by_email_and_institutional_id(self, _mock_mail):
        # Step 1: Submit library registration without any password
        resp = self.client.post(reverse("accounts:signup"), {
            "action": "send_otp",
            "library_name": "Falakata Central Library",
            "institute_type": "Institution",
            "institute_name": "Falakata Polytechnic",
            "institute_email": "libadmin@example.com",
            "phone_number": "9876543210",
            "address": "Main Road",
            "district": "Alipurduar",
            "state": "West Bengal",
            "country": "India",
            "admin_full_name": "Arindam Das",
            "declaration": "accepted",
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        reg_otp = _extract_otp(mail.outbox[-1])
        self.assertEqual(len(reg_otp), 6)

        # Step 2: Verify registration OTP -> Library & User created
        verify_resp = self.client.post(reverse("accounts:signup"), {
            "action": "verify_otp",
            "otp_code": reg_otp,
        })
        self.assertRedirects(verify_resp, "/authentication/sign_in/", fetch_redirect_response=False)
        lib = Library.objects.get(institute_email="libadmin@example.com")
        self.assertTrue(lib.library_code.startswith("DG-"))
        self.assertFalse(lib.user.has_usable_password())
        self.assertEqual(mail.outbox[-1].to, ["libadmin@example.com"])
        self.assertIn("Registration Confirmed", mail.outbox[-1].subject)
        self.assertIn(lib.user.username, mail.outbox[-1].body)
        self.assertIn(lib.library_code, mail.outbox[-1].body)

        # Email ID & Library Code are rejected on Library Sign-In (User ID + OTP only)
        before_count = len(mail.outbox)
        self.client.post(reverse("accounts:signin"), {
            "action": "send_otp",
            "username": "libadmin@example.com",
        })
        self.client.post(reverse("accounts:signin"), {
            "action": "send_otp",
            "username": lib.library_code,
        })
        self.assertEqual(len(mail.outbox), before_count)

        # Login using Provided User ID (username) + OTP succeeds
        self.client.post(reverse("accounts:signin"), {
            "action": "send_otp",
            "username": lib.user.username,
        })
        otp_c = _extract_otp(mail.outbox[-1])
        login_c = self.client.post(reverse("accounts:signin"), {
            "action": "verify_otp",
            "otp_code": otp_c,
        })
        self.assertRedirects(login_c, "/authentication/admin_dashboard/", fetch_redirect_response=False)
        self.assertEqual(mail.outbox[-1].to, ["libadmin@example.com"])
        self.assertIn("Login Confirmation", mail.outbox[-1].subject)
        self.assertIn(lib.user.username, mail.outbox[-1].body)

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_portal_student_otp_login_by_email_and_institutional_id(self, _mock_mail):
        plan = Plan.objects.create(
            name="Pro",
            slug="pro",
            tier=Plan.TIER_PRO,
            price=999,
            duration_days=30,
            allow_student_portal=True,
        )
        admin_user = User.objects.create_user(username="libowner", password=None)
        lib = Library.objects.create(
            user=admin_user,
            library_name="Campus Library",
            institute_name="Dooars College",
            institute_type="Institution",
            institute_email="campus@example.com",
            address="Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        Subscription.objects.create(
            library=lib,
            plan=plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )
        student = Member.objects.create(
            owner=admin_user,
            role="student",
            member_id="INST-STU-007",
            roll_number="ROLL2026-07",
            first_name="Ananya",
            last_name="Roy",
            email="ananya@example.com",
            phone="9876543211",
            date_of_birth=date(2004, 1, 15),
            gender="F",
        )

        from portal.services import provision_portal_account
        portal_user, _, _ = provision_portal_account(student, library=lib, send_email=False)
        self.assertIsNotNone(portal_user)
        self.assertTrue(portal_user.username.startswith("USR"))
        self.assertNotEqual(portal_user.username, student.member_id)

        # Student ID & Email ID are rejected on Student Portal login (User ID + OTP only)
        self.client.post(reverse("portal:student_login"), {
            "action": "send_otp",
            "username": "INST-STU-007",
        })
        self.client.post(reverse("portal:student_login"), {
            "action": "send_otp",
            "username": "ananya@example.com",
        })
        self.assertEqual(len(mail.outbox), 0)

        # Login strictly using User ID -> OTP sent to student email
        self.client.post(reverse("portal:student_login"), {
            "action": "send_otp",
            "username": portal_user.username,
        })
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[-1].to, ["ananya@example.com"])
        otp1 = _extract_otp(mail.outbox[-1])
        resp1 = self.client.post(reverse("portal:student_login"), {
            "action": "verify_otp",
            "otp_code": otp1,
        })
        self.assertRedirects(resp1, reverse("portal:student_dashboard"))
        self.assertEqual(mail.outbox[-1].to, ["ananya@example.com"])
        self.assertIn("Login Confirmation", mail.outbox[-1].subject)
        self.assertIn(portal_user.username, mail.outbox[-1].body)

    def test_email_anti_spam_headers_and_recipient_validation(self):
        html = email_service.build_html_email("Verification", "<p>Your code is 123456.</p>")
        self.assertNotIn('href="#"', html)
        self.assertNotIn("Unsubscribe", html)

        with override_settings(
            EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
            EMAIL_HOST_USER="dooarsprajukti@gmail.com",
            DEFAULT_FROM_EMAIL="dooarsprajukti@gmail.com",
        ):
            email_service._send_email_task("123456 is your Dooars Granthika Login OTP", "OTP: 123456", html, "user@example.com")
            self.assertEqual(len(mail.outbox), 1)
            msg = mail.outbox[0]
            self.assertEqual(msg.from_email, "Dooars Granthika <dooarsprajukti@gmail.com>")
            self.assertEqual(msg.reply_to, ["dooarsprajukti@gmail.com"])
            self.assertEqual(msg.extra_headers.get("Auto-Submitted"), "auto-generated")
            self.assertEqual(msg.extra_headers.get("X-Auto-Response-Suppress"), "OOF, AutoReply")

        with override_settings(EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend"):
            self.assertFalse(email_service.is_deliverable_recipient("not-an-email"))
            self.assertFalse(email_service.is_deliverable_recipient("fake@example.com"))
            self.assertFalse(email_service.is_deliverable_recipient("user@nonexistent-domain-xyz-99999.invalid"))

    def test_indian_library_types_and_cascading_location_dropdowns(self):
        signup_page = self.client.get(reverse("accounts:signup"))
        self.assertEqual(signup_page.status_code, 200)
        html = signup_page.content.decode("utf-8")
        self.assertIn("location_cascade.js", html)
        self.assertIn("<optgroup label=\"Academic Library Sub-Types\">", html)
        self.assertIn("School Library", html)
        self.assertIn("District Library", html)
        self.assertIn("Law / Court Library", html)
        self.assertIn("Digital Library", html)
        self.assertIn('<select\n                id="country"', html)
        self.assertIn('<select\n                id="state"', html)
        self.assertIn('<select\n                id="district"', html)

        valid_types = Library.valid_institute_types()
        for expected in (
            "Institution",
            "government_rural",
            "government_urban",
            "national_library",
            "school_library",
            "district_library",
            "medical_health_library",
            "digital_library",
            "government_run",
        ):
            self.assertIn(expected, valid_types)

        school_user = User.objects.create_user(username="school1", password="!")
        school_lib = Library.objects.create(
            user=school_user,
            library_name="Alipurduar High School Library",
            institute_name="Alipurduar High School",
            institute_type="school_library",
            institute_email="school1@example.com",
            address="Station Road",
            district="Alipurduar",
            state="West Bengal",
            country="India",
        )
        self.assertTrue(school_lib.is_academic_institution)
        self.assertEqual(school_lib.get_institute_type_display(), "School Library")

    def test_terms_privacy_and_registration_declaration_acknowledgements(self):
        terms_resp = self.client.get(reverse("terms"))
        self.assertEqual(terms_resp.status_code, 200)
        terms_html = terms_resp.content.decode("utf-8")
        self.assertIn("Version 1.0", terms_html)
        self.assertIn("21 December 2026", terms_html)
        self.assertIn("16. Contact and grievances", terms_html)
        self.assertNotIn("[INSERT", terms_html)

        privacy_resp = self.client.get(reverse("privacy"))
        self.assertEqual(privacy_resp.status_code, 200)
        privacy_html = privacy_resp.content.decode("utf-8")
        self.assertIn("Version 1.0", privacy_html)
        self.assertIn("15. Privacy contact and grievance details", privacy_html)
        self.assertIn("DPDP", privacy_html)
        self.assertNotIn("[INSERT", privacy_html)

        signup_html = self.client.get(reverse("accounts:signup")).content.decode("utf-8")
        self.assertIn('name="declaration_terms"', signup_html)
        self.assertIn('name="declaration_privacy"', signup_html)
        self.assertIn('name="declaration_authority"', signup_html)
        self.assertIn('name="marketing_opt_in"', signup_html)
        self.assertNotIn("Owner Pre-Publication Checklist", signup_html)

        # Incomplete required checkboxes must be rejected
        bad_resp = self.client.post(reverse("accounts:signup"), {
            "action": "send_otp",
            "library_name": "Test Legal Library",
            "institute_type": "public_library",
            "institute_email": "legal@example.com",
            "address": "Main St",
            "district": "Alipurduar",
            "state": "West Bengal",
            "country": "India",
            "admin_full_name": "Test Admin",
            "declaration_terms": "accepted",
            "declaration_privacy": "accepted",
        })
        self.assertEqual(bad_resp.status_code, 200)
        self.assertFalse(Library.objects.filter(institute_email="legal@example.com").exists())
