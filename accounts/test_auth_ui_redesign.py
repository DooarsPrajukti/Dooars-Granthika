import io
import re
from datetime import date
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from accounts.models import Library
from core import email_service
from members.models import (
    Member,
    MemberApplication,
    MemberApplicationStatusHistory,
    encrypt_application_identity_document,
)
from subscriptions.models import Plan, Subscription


def _make_png():
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "#06B6D4").save(buf, format="PNG")
    return buf.getvalue()


PNG_BYTES = _make_png()


def _sync_send_basic_email(subject, plain_message, html_message, recipient):
    email_service._send_email_task(subject, plain_message, html_message, recipient)
    return True


def _extract_otp(message):
    match = re.search(r"\b(\d{6})\b", message.subject) or re.search(r"\b(\d{6})\b", message.body)
    return match.group(1) if match else ""


@override_settings(SECURE_SSL_REDIRECT=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AuthAndPublicOnboardingUITests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()

        # Academic library + student/teacher members
        self.acad_owner = User.objects.create_user(
            username="DGACDAD12260001", email="acad-admin@example.com", password=None
        )
        self.acad_lib = Library.objects.create(
            user=self.acad_owner,
            library_name="Alipurduar Academic Library",
            institute_name="Alipurduar College",
            institute_type="college_library",
            institute_email="acad-admin@example.com",
            address="College Para",
            district="Alipurduar",
            state="West Bengal",
            country="India",
        )
        self.acad_lib.rules.is_setup_complete = True
        self.acad_lib.rules.save(update_fields=["is_setup_complete"])

        # Public library + member
        self.pub_owner = User.objects.create_user(
            username="DGPUBAD12260002", email="pub-admin@example.com", password=None
        )
        self.pub_lib = Library.objects.create(
            user=self.pub_owner,
            library_name="Dooars Public Library",
            institute_name="",
            institute_type="public_library",
            institute_email="pub-admin@example.com",
            address="Station Road",
            district="Alipurduar",
            state="West Bengal",
            country="India",
        )
        self.pub_lib.rules.is_setup_complete = True
        self.pub_lib.rules.save(update_fields=["is_setup_complete"])

        self.free_plan = Plan.objects.create(
            name="Basic Free",
            slug="free",
            tier=Plan.TIER_BASIC,
            price=0,
            is_free=True,
            is_active=True,
            is_draft=False,
            max_members=10,
            max_books=50,
            max_book_copies=100,
        )
        Subscription.objects.create(
            library=self.pub_lib,
            plan=self.free_plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today(),
        )

        self.member_user = User.objects.create_user(
            username="DGPUBMEM12260001", email="reader@example.com", password=None
        )
        self.member = Member.objects.create(
            owner=self.pub_owner,
            user=self.member_user,
            role="general",
            member_id="DGPUBMEM12260001",
            first_name="Arup",
            last_name="Roy",
            email="reader@example.com",
            phone="9876543210",
            date_of_birth=date(1998, 6, 15),
            gender="M",
            status="active",
        )

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_member_signin_ui_and_otp_login_flow(self, _mock_email):
        resp = self.client.get(reverse("accounts:signin"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("auth_system.css", html)
        self.assertIn("Member Sign In", html)
        self.assertIn(reverse("members:application_directory"), html)
        self.assertIn(reverse("members:application_tracking"), html)
        self.assertIn(reverse("accounts:admin_signin"), html)
        self.assertNotIn(reverse("accounts:signup"), html)

        # Invalid identifier fails gracefully
        bad_resp = self.client.post(reverse("accounts:signin"), {"action": "send_otp", "username": "NOPE123"})
        self.assertEqual(bad_resp.status_code, 200)
        self.assertContains(bad_resp, "No account found")

        # Valid Member ID sends OTP and shows verification screen
        send_resp = self.client.post(reverse("accounts:signin"), {
            "action": "send_otp",
            "username": self.member_user.username,
        })
        self.assertEqual(send_resp.status_code, 200)
        self.assertContains(send_resp, "Verify OTP")
        otp = _extract_otp(mail.outbox[-1])
        self.assertEqual(len(otp), 6)

        verify_resp = self.client.post(reverse("accounts:signin"), {
            "otp_code": otp,
            "remember_me": "on",
        })
        self.assertEqual(verify_resp.status_code, 302)

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_admin_signin_ui_role_isolation_and_otp_login(self, _mock_email):
        resp = self.client.get(reverse("accounts:admin_signin"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("auth_system.css", html)
        self.assertIn("Admin Sign In", html)
        self.assertIn("Secure Admin Access", html)
        self.assertIn(reverse("accounts:signup"), html)

        # Library Code is rejected on Admin Sign In
        code_block = self.client.post(reverse("accounts:admin_signin"), {
            "action": "send_otp",
            "username": self.pub_lib.library_code,
        })
        self.assertContains(code_block, "No account found for that User ID")

        # Member ID is blocked on Admin Sign In
        mem_block = self.client.post(reverse("accounts:admin_signin"), {
            "action": "send_otp",
            "username": self.member_user.username,
        })
        self.assertContains(mem_block, "must sign in via the Sign In button")

        # Registered Admin Email signs in cleanly via OTP
        email_send = self.client.post(reverse("accounts:admin_signin"), {
            "action": "send_otp",
            "username": "pub-admin@example.com",
        })
        self.assertEqual(email_send.status_code, 200)
        email_otp = _extract_otp(mail.outbox[-1])
        email_verify = self.client.post(reverse("accounts:admin_signin"), {
            "otp_code": email_otp,
        })
        self.assertRedirects(email_verify, "/authentication/admin_dashboard/", fetch_redirect_response=False)
        self.client.post(reverse("accounts:signout"))

        # Valid Admin ID also signs in cleanly
        from django.core.cache import cache
        cache.clear()
        send_resp = self.client.post(reverse("accounts:admin_signin"), {
            "action": "send_otp",
            "username": self.pub_owner.username,
        })
        self.assertEqual(send_resp.status_code, 200)
        otp = _extract_otp(mail.outbox[-1])
        verify_resp = self.client.post(reverse("accounts:admin_signin"), {
            "otp_code": otp,
        })
        self.assertRedirects(verify_resp, "/authentication/admin_dashboard/", fetch_redirect_response=False)

    def test_apply_for_membership_directory_and_multistep_wizard(self):
        dir_resp = self.client.get(reverse("members:application_directory"))
        self.assertEqual(dir_resp.status_code, 200)
        self.assertContains(dir_resp, "Dooars Public Library")
        self.assertNotContains(dir_resp, "Alipurduar Academic Library")

        form_resp = self.client.get(reverse("members:application_register", args=[self.pub_lib.library_code]))
        self.assertEqual(form_resp.status_code, 200)
        form_html = form_resp.content.decode("utf-8")
        self.assertIn('data-step-pane="1"', form_html)
        self.assertIn('data-step-pane="2"', form_html)
        self.assertIn('data-step-pane="3"', form_html)
        self.assertIn('data-step-pane="4"', form_html)
        self.assertIn("data-dropzone", form_html)

        with patch("members.application_views._send_application_update", return_value=True):
            post_resp = self.client.post(
                reverse("members:application_register", args=[self.pub_lib.library_code]),
                {
                    "category": "general",
                    "full_name": "Neha Das",
                    "date_of_birth": "2001-08-12",
                    "phone": "9812345678",
                    "email": "neha.das@example.com",
                    "id_type": "voter",
                    "identity_consent": "on",
                    "photo": SimpleUploadedFile("photo.png", PNG_BYTES, content_type="image/png"),
                    "identity_document": SimpleUploadedFile("voter.pdf", b"%PDF-1.4\nvoter\n%%EOF", content_type="application/pdf"),
                },
            )
        self.assertEqual(post_resp.status_code, 200)
        app = MemberApplication.objects.get(email="neha.das@example.com")
        self.assertContains(post_resp, app.application_number)
        self.assertContains(post_resp, "Application submitted")

    def test_track_application_lookup_timeline_and_conditional_statuses(self):
        track_page = self.client.get(reverse("members:application_tracking"))
        self.assertEqual(track_page.status_code, 200)
        self.assertContains(track_page, "Track Application")

        # Not found lookup
        miss_resp = self.client.post(reverse("members:application_tracking"), {
            "application_number": "DG-2026-NONE01",
            "phone": "9000000000",
        }, follow=True)
        self.assertContains(miss_resp, "did not match")

        # Information required conditional UI
        app = MemberApplication.objects.create(
            library=self.pub_lib,
            category="general",
            first_name="Suman",
            last_name="Paul",
            email="suman@example.com",
            phone="9876512345",
            date_of_birth=date(2000, 1, 10),
            photo=PNG_BYTES,
            id_type="aadhaar",
            identity_document=encrypt_application_identity_document(b"secret-doc"),
            identity_document_mime_type="application/pdf",
            identity_document_name="aadhaar.pdf",
            identity_consent=True,
            status=MemberApplication.STATUS_INFORMATION_REQUIRED,
            information_request="Upload a clearer scan of your ID.",
        )
        MemberApplicationStatusHistory.objects.create(
            application=app,
            new_status=MemberApplication.STATUS_SUBMITTED,
            applicant_remarks="Application submitted.",
        )
        MemberApplicationStatusHistory.objects.create(
            application=app,
            previous_status=MemberApplication.STATUS_SUBMITTED,
            new_status=MemberApplication.STATUS_INFORMATION_REQUIRED,
            changed_by=self.pub_owner,
            applicant_remarks="Upload a clearer scan of your ID.",
        )

        self.client.post(reverse("members:application_tracking"), {
            "application_number": app.application_number,
            "phone": app.phone,
        })
        dash_info = self.client.get(reverse("members:application_tracking_dashboard"))
        self.assertContains(dash_info, app.application_number)
        self.assertContains(dash_info, "Additional Information Requested")
        self.assertContains(dash_info, "Upload a clearer scan of your ID.")

        # Rejected conditional UI
        app.status = MemberApplication.STATUS_REJECTED
        app.rejection_reason = "Outside library service district."
        app.save(update_fields=["status", "rejection_reason"])
        dash_rej = self.client.get(reverse("members:application_tracking_dashboard"))
        self.assertContains(dash_rej, "Application Not Approved")
        self.assertContains(dash_rej, "Outside library service district.")

        # Approved / Account Activated conditional UI
        app.status = MemberApplication.STATUS_ACCOUNT_ACTIVATED
        app.member = self.member
        app.save(update_fields=["status", "member"])
        dash_ok = self.client.get(reverse("members:application_tracking_dashboard"))
        self.assertContains(dash_ok, "Membership Approved")
        self.assertContains(dash_ok, reverse("accounts:signin"))

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_signup_wizard_ui_and_library_otp_registration(self, _mock_email):
        get_resp = self.client.get(reverse("accounts:signup"))
        self.assertEqual(get_resp.status_code, 200)
        html = get_resp.content.decode("utf-8")
        self.assertIn('data-signup-pane="1"', html)
        self.assertIn('data-signup-pane="2"', html)
        self.assertIn('data-signup-pane="3"', html)
        self.assertIn('data-signup-pane="4"', html)
        self.assertIn("location_cascade.js", html)

        # Missing declaration is rejected
        bad_post = self.client.post(reverse("accounts:signup"), {
            "action": "send_otp",
            "library_name": "Siliguri Readers Club",
            "institute_type": "public_library",
            "institute_email": "siliguri@example.com",
            "address": "Hill Cart Rd",
            "district": "Darjeeling",
            "state": "West Bengal",
            "country": "India",
            "admin_full_name": "Kunal Das",
        })
        self.assertEqual(bad_post.status_code, 200)
        self.assertContains(bad_post, "Please accept all three required registration acknowledgements")

        # Missing library logo is rejected (mandatory)
        no_logo_post = self.client.post(reverse("accounts:signup"), {
            "action": "send_otp",
            "library_name": "Siliguri Readers Club",
            "institute_type": "public_library",
            "institute_email": "siliguri@example.com",
            "phone_number": "9876500099",
            "address": "Hill Cart Rd",
            "district": "Darjeeling",
            "state": "West Bengal",
            "country": "India",
            "admin_full_name": "Kunal Das",
            "declaration_terms": "accepted",
            "declaration_privacy": "accepted",
            "declaration_authority": "accepted",
        })
        self.assertEqual(no_logo_post.status_code, 200)
        self.assertContains(no_logo_post, "Library logo is required")

        # Complete Step 1-4 payload with mandatory logo sends OTP & registers library
        ok_post = self.client.post(reverse("accounts:signup"), {
            "action": "send_otp",
            "library_name": "Siliguri Readers Club",
            "institute_type": "public_library",
            "institute_email": "siliguri@example.com",
            "phone_number": "9876500099",
            "address": "Hill Cart Rd",
            "district": "Darjeeling",
            "state": "West Bengal",
            "country": "India",
            "admin_full_name": "Kunal Das",
            "declaration_terms": "accepted",
            "declaration_privacy": "accepted",
            "declaration_authority": "accepted",
            "library_logo": SimpleUploadedFile("lib-logo.png", PNG_BYTES, content_type="image/png"),
        })
        self.assertEqual(ok_post.status_code, 200)
        self.assertContains(ok_post, "Email Verification OTP")
        otp = _extract_otp(mail.outbox[-1])

        verify_post = self.client.post(reverse("accounts:signup"), {
            "action": "verify_otp",
            "otp_code": otp,
        })
        self.assertRedirects(verify_post, reverse("accounts:admin_signin"))
        created_lib = Library.objects.get(institute_email="siliguri@example.com")
        self.assertTrue(bool(created_lib.library_logo))
