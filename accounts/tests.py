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


def _make_logo_upload(name="logo.png"):
    import io
    from PIL import Image
    from django.core.files.uploadedfile import SimpleUploadedFile

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color="teal").save(buf, format="PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PasswordlessOTPLibraryAndPortalTests(TestCase):
    def setUp(self):
        self.client = Client()

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_library_otp_registration_and_admin_user_id_login(self, _mock_mail):
        # Home page exposes Sign In, Admin, and Register your library CTA (no separate portal login links)
        home_html = self.client.get(reverse("home")).content.decode("utf-8")
        self.assertIn(reverse("accounts:signin"), home_html)
        self.assertIn(reverse("accounts:admin_signin"), home_html)
        self.assertIn(reverse("accounts:signup"), home_html)
        self.assertNotIn(reverse("portal:student_login"), home_html)
        self.assertNotIn(reverse("portal:teacher_login"), home_html)
        self.assertNotIn(reverse("portal:member_login"), home_html)

        # Unified Sign In does NOT link to Sign Up; Admin page DOES link to Sign Up
        signin_html = self.client.get(reverse("accounts:signin")).content.decode("utf-8")
        self.assertNotIn(reverse("accounts:signup"), signin_html)
        admin_signin_html = self.client.get(reverse("accounts:admin_signin")).content.decode("utf-8")
        self.assertIn(reverse("accounts:signup"), admin_signin_html)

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
            "library_logo": _make_logo_upload(),
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        reg_otp = _extract_otp(mail.outbox[-1])
        self.assertEqual(len(reg_otp), 6)

        # Step 2: The shared auth script disables the submit button, which can
        # omit its name/value from POST. An OTP-only POST must still verify.
        verify_resp = self.client.post(reverse("accounts:signup"), {
            "otp_code": reg_otp,
        })
        self.assertRedirects(verify_resp, reverse("accounts:admin_signin"), fetch_redirect_response=False)
        lib = Library.objects.get(institute_email="libadmin@example.com")
        self.assertTrue(lib.library_code.startswith("DG-"))
        self.assertRegex(lib.user.username, r"^DGFALAD\d{4}\d{4}$")
        self.assertFalse(lib.user.has_usable_password())
        self.assertEqual(mail.outbox[-1].to, ["libadmin@example.com"])
        self.assertIn("Registration Confirmed", mail.outbox[-1].subject)
        self.assertIn(lib.user.username, mail.outbox[-1].body)
        self.assertIn(lib.library_code, mail.outbox[-1].body)

        from django.core.cache import cache
        cache.clear()
        # Library Code is rejected on Admin Sign-In and unified Sign-In; Admin Email is rejected on unified Sign-In
        before_count = len(mail.outbox)
        self.client.post(reverse("accounts:admin_signin"), {"action": "send_otp", "username": lib.library_code})
        self.client.post(reverse("accounts:signin"), {"action": "send_otp", "username": lib.library_code})
        self.client.post(reverse("accounts:signin"), {"action": "send_otp", "username": "libadmin@example.com"})
        self.assertEqual(len(mail.outbox), before_count)

        # Login via dedicated Admin button using Registered Email + OTP succeeds
        self.client.post(reverse("accounts:admin_signin"), {
            "action": "send_otp",
            "username": "libadmin@example.com",
        })
        self.assertEqual(len(mail.outbox), before_count + 1)
        otp_adm_email = _extract_otp(mail.outbox[-1])
        login_adm_email = self.client.post(reverse("accounts:admin_signin"), {
            "otp_code": otp_adm_email,
        })
        self.assertRedirects(login_adm_email, "/authentication/admin_dashboard/", fetch_redirect_response=False)
        self.client.post(reverse("accounts:signout"))

        # Login via dedicated Admin button using User ID + OTP succeeds
        before_uid_count = len(mail.outbox)
        self.client.post(reverse("accounts:admin_signin"), {
            "action": "send_otp",
            "username": lib.user.username,
        })
        self.assertEqual(len(mail.outbox), before_uid_count + 1)
        otp_adm = _extract_otp(mail.outbox[-1])
        login_adm = self.client.post(reverse("accounts:admin_signin"), {
            "otp_code": otp_adm,
        })
        self.assertRedirects(login_adm, "/authentication/admin_dashboard/", fetch_redirect_response=False)
        self.assertEqual(mail.outbox[-1].to, ["libadmin@example.com"])
        self.assertIn("Login Confirmation", mail.outbox[-1].subject)
        self.assertIn(lib.user.username, mail.outbox[-1].body)
        logout_resp = self.client.post(reverse("accounts:signout"))
        self.assertRedirects(logout_resp, "/?signed_out=1", fetch_redirect_response=False)

        # Admin User ID MUST be rejected on the Teacher/Student/Member Sign In portal
        mail_count_before_block = len(mail.outbox)
        blocked_resp = self.client.post(reverse("accounts:signin"), {
            "action": "send_otp",
            "username": lib.user.username,
        })
        self.assertEqual(blocked_resp.status_code, 200)
        self.assertEqual(len(mail.outbox), mail_count_before_block)
        self.assertIn("Admin Login", blocked_resp.content.decode("utf-8"))
        self.assertFalse(blocked_resp.wsgi_request.user.is_authenticated)

        # Even if a stale session tries verify_otp on accounts:signin for an Admin, it is blocked
        session = self.client.session
        session["lib_login_pending"] = {
            "user_id": lib.user.pk,
            "otp_identifier": f"u:{lib.user.pk}:libadmin@example.com",
            "recipient_email": "libadmin@example.com",
            "otp_id": None,
        }
        session.save()
        verify_blocked = self.client.post(reverse("accounts:signin"), {
            "action": "verify_otp",
            "otp_code": "123456",
        })
        self.assertRedirects(verify_blocked, reverse("accounts:signin"), fetch_redirect_response=False)
        self.assertFalse(verify_blocked.wsgi_request.user.is_authenticated)

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_portal_student_otp_login_strict_user_id_and_library_branding(self, _mock_mail):
        import io
        from PIL import Image

        logo_buf = io.BytesIO()
        Image.new("RGB", (8, 8), color="teal").save(logo_buf, format="PNG")
        logo_bytes = logo_buf.getvalue()

        plan = Plan.objects.create(
            name="Pro",
            slug="pro",
            tier=Plan.TIER_PRO,
            price=999,
            duration_days=30,
            is_active=True,
            is_draft=False,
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
            library_logo=logo_bytes,
            library_logo_mime="image/png",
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
        self.assertEqual(portal_user.username, student.member_id)

        # Old separate portal login URLs redirect cleanly to unified Sign In
        self.assertRedirects(self.client.get(reverse("portal:portal_home")), reverse("accounts:signin"), fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse("portal:student_login")), reverse("accounts:signin"), fetch_redirect_response=False)

        # Student ID is rejected on Admin Sign-In button
        self.client.post(reverse("accounts:admin_signin"), {
            "action": "send_otp",
            "username": portal_user.username,
        })
        self.assertEqual(len(mail.outbox), 0)

        # Roll Number MUST be rejected on unified Sign In
        self.client.post(reverse("accounts:signin"), {
            "action": "send_otp",
            "username": "ROLL2026-07",
        })
        self.assertEqual(len(mail.outbox), 0)

        # Unauthenticated request to portal library_logo must redirect
        self.assertEqual(self.client.get(reverse("portal:library_logo")).status_code, 302)

        # Login using Student ID + Email OTP on unified Sign In routes straight to Student Dashboard
        self.client.post(reverse("accounts:signin"), {
            "action": "send_otp",
            "username": student.member_id,
        })
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[-1].to, ["ananya@example.com"])
        otp1 = _extract_otp(mail.outbox[-1])
        resp1 = self.client.post(reverse("accounts:signin"), {
            "action": "verify_otp",
            "otp_code": otp1,
        })
        self.assertRedirects(resp1, reverse("portal:student_dashboard"))
        self.client.post(reverse("portal:portal_logout"))

        # Login using Student Registered Email + Email OTP ALSO routes straight to Student Dashboard
        mail.outbox.clear()
        self.client.post(reverse("accounts:signin"), {
            "action": "send_otp",
            "username": "ananya@example.com",
        })
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[-1].to, ["ananya@example.com"])
        otp_email = _extract_otp(mail.outbox[-1])
        resp_email = self.client.post(reverse("accounts:signin"), {
            "action": "verify_otp",
            "otp_code": otp_email,
        })
        self.assertRedirects(resp_email, reverse("portal:student_dashboard"))
        self.assertEqual(mail.outbox[-1].to, ["ananya@example.com"])
        self.assertIn("Login Confirmation", mail.outbox[-1].subject)
        self.assertIn(portal_user.username, mail.outbox[-1].body)

        # After login, Student Dashboard displays that specific library's name & logo
        dash = self.client.get(reverse("portal:student_dashboard"))
        self.assertEqual(dash.status_code, 200)
        dash_html = dash.content.decode("utf-8")
        self.assertIn("Campus Library", dash_html)
        self.assertIn("Dooars College", dash_html)
        self.assertIn(reverse("portal:library_logo"), dash_html)

        logo_resp = self.client.get(reverse("portal:library_logo"))
        self.assertEqual(logo_resp.status_code, 200)
        self.assertEqual(logo_resp["Content-Type"], "image/png")
        self.assertEqual(logo_resp["X-Content-Type-Options"], "nosniff")
        self.assertEqual(logo_resp.content, logo_bytes)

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

    def test_otp_delivery_failure_does_not_fake_success(self):
        from core.models import OTPVerification
        with patch("core.email_service.send_otp_email", return_value=False):
            resp = self.client.post(reverse("accounts:signup"), {
                "action": "send_otp",
                "library_name": "SMTP Fail Library",
                "institute_type": "public_library",
                "institute_email": "smtpfail@example.com",
                "phone_number": "9876543210",
                "address": "Road",
                "district": "Alipurduar",
                "state": "West Bengal",
                "country": "India",
                "admin_full_name": "Test Admin",
                "declaration": "accepted",
                "library_logo": _make_logo_upload("smtp.png"),
            })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Unable to send verification OTP email")
        # OTP record must be invalidated on failed delivery
        self.assertFalse(
            OTPVerification.objects.filter(recipient_email="smtpfail@example.com", is_used=False).exists()
        )

    def test_teacher_and_member_email_otp_login(self):
        plan = Plan.objects.create(
            name="Pro All",
            slug="pro-all",
            tier=Plan.TIER_PRO,
            price=999,
            is_active=True,
            is_draft=False,
            duration_days=30,
            allow_teacher_portal=True,
            allow_member_portal=True,
        )
        # Teacher (academic library)
        inst_admin = User.objects.create_user(username="inst_e1", password=None)
        inst_lib = Library.objects.create(
            user=inst_admin, library_name="Inst E1", institute_name="College E1",
            institute_type="college_library", institute_email="inste1@example.com",
            address="Road", district="Alipurduar", state="WB", country="India",
        )
        Subscription.objects.create(
            library=inst_lib, plan=plan, status=Subscription.STATUS_ACTIVE,
            start_date=date.today(), expiry_date=date.today() + timedelta(days=30),
        )
        teacher = Member.objects.create(
            owner=inst_admin, role="teacher", member_id="TCH-E1",
            first_name="Suman", last_name="Sen", email="teacher.e1@example.com",
            phone="9876500001", date_of_birth=date(1986, 3, 1), gender="M",
        )
        # Rural general member
        pub_admin = User.objects.create_user(username="pub_e1", password=None)
        pub_lib = Library.objects.create(
            user=pub_admin, library_name="Pub E1", institute_name="Village Library",
            institute_type="government_rural", institute_email="pube1@example.com",
            address="Road", district="Alipurduar", state="WB", country="India",
        )
        Subscription.objects.create(
            library=pub_lib, plan=plan, status=Subscription.STATUS_ACTIVE,
            start_date=date.today(), expiry_date=date.today() + timedelta(days=30),
        )
        gen = Member.objects.create(
            owner=pub_admin, role="general", member_id="MEM-E1",
            first_name="Bikash", last_name="Das", email="member.e1@example.com",
            phone="9876500002", date_of_birth=date(1993, 6, 1), gender="M",
        )
        from portal.services import provision_portal_account
        t_user, _, _ = provision_portal_account(teacher, library=inst_lib, send_email=False)
        m_user, _, _ = provision_portal_account(gen, library=pub_lib, send_email=False)

        # Teacher & Member IDs MUST be rejected on Admin Login portal
        before_adm = len(mail.outbox)
        self.client.post(reverse("accounts:admin_signin"), {"action": "send_otp", "username": teacher.member_id})
        self.client.post(reverse("accounts:admin_signin"), {"action": "send_otp", "username": m_user.username})
        self.assertEqual(len(mail.outbox), before_adm)

        # Teacher login through Portal Sign In (Member ID -> teacher_dashboard)
        self.assertEqual(t_user.username, teacher.member_id)
        self.client.post(reverse("accounts:signin"), {"action": "send_otp", "username": teacher.member_id})
        t_otp = _extract_otp(mail.outbox[-1])
        t_resp = self.client.post(reverse("accounts:signin"), {"otp_code": t_otp})
        self.assertRedirects(t_resp, reverse("portal:teacher_dashboard"))
        self.client.post(reverse("portal:portal_logout"))

        # General member login through unified Sign In (User ID / Email -> member_dashboard)
        self.client.post(reverse("accounts:signin"), {"action": "send_otp", "username": m_user.username})
        m_otp = _extract_otp(mail.outbox[-1])
        m_resp = self.client.post(reverse("accounts:signin"), {"otp_code": m_otp})
        self.assertRedirects(m_resp, reverse("portal:member_dashboard"))

    def test_security_regression_clearance_xss_webhook_and_uploads(self):
        from decimal import Decimal
        from books.models import Book, Category
        from finance.models import Fine, PaymentSettings
        from transactions.models import Transaction
        from portal.forms import StudyMaterialForm
        from django.core.files.uploadedfile import SimpleUploadedFile

        admin_user = User.objects.create_user(username="sec_lib", password=None)
        lib = Library.objects.create(
            user=admin_user, library_name="Sec Library", institute_name="Sec Inst",
            institute_type="Institution", institute_email="sec@example.com",
            address="Main Road", district="Alipurduar", state="WB", country="India",
        )
        lib.rules.is_setup_complete = True
        lib.rules.save()

        # 1. Clearance MUST block member with active loan & unpaid finance.Fine
        m = Member.objects.create(
            owner=admin_user, role="student", member_id="SEC-STU-1",
            first_name="Test", last_name="Due", email="due@example.com",
            phone="9876500009", date_of_birth=date(2004, 1, 1), gender="M",
        )
        cat = Category.objects.create(owner=admin_user, name="</script><script>alert(1)</script>", slug="xss-cat")
        b = Book.objects.create(owner=admin_user, isbn="SEC-ISBN-1", title="Sec Book", author="Author", category=cat)
        txn = Transaction.objects.create(
            library=lib, member=m, book=b,
            issue_date=date.today() - timedelta(days=20),
            due_date=date.today() - timedelta(days=5),
            status=Transaction.STATUS_OVERDUE,
        )
        Fine.objects.create(library=lib, transaction=txn, fine_type=Fine.TYPE_OVERDUE, amount=Decimal("50.00"))
        self.client.force_login(admin_user)
        cc = self.client.post(reverse("members:clearance_check"), {"member_id": "SEC-STU-1"}).json()
        self.assertTrue(cc["success"])
        self.assertFalse(cc["data"]["is_cleared"])
        self.assertEqual(cc["data"]["pending_books"], 1)
        self.assertEqual(cc["data"]["pending_fines"], 50.0)

        # 2. Dashboard MUST escape </script> inside category JSON (json_script)
        dash_html = self.client.get(reverse("accounts:admin_dashboard")).content.decode("utf-8")
        self.assertNotIn("</script><script>alert(1)</script>", dash_html)
        self.assertIn("\\u003C/script\\u003E", dash_html)

        # 3. Razorpay webhook MUST fail closed (403) when webhook_secret is unset
        PaymentSettings.objects.create(library=lib, key_id="rzp_test_123", is_active=True, webhook_secret="")
        wh = self.client.post(
            reverse("finance:razorpay_webhook", args=[lib.pk]),
            data='{"event":"payment.captured"}',
            content_type="application/json",
        )
        self.assertEqual(wh.status_code, 403)

        # 4. Razorpay payment_success MUST reject GET (405)
        self.assertEqual(self.client.get(reverse("finance:payment_success")).status_code, 405)

        # 5. StudyMaterialForm MUST reject .html / .svg uploads and ftp:// URLs
        bad_html_form = StudyMaterialForm(
            data={"title": "Bad", "material_type": "note"},
            files={"upload_file": SimpleUploadedFile("evil.html", b"<script>alert(1)</script>", content_type="text/html")},
        )
        self.assertFalse(bad_html_form.is_valid())
        bad_url_form = StudyMaterialForm(
            data={"title": "Bad URL", "material_type": "link", "external_url": "ftp://example.com/a"},
        )
        self.assertFalse(bad_url_form.is_valid())

        # 6. member_edit with None academic FKs & general area_type MUST render 200 (no VariableDoesNotExist)
        self.assertEqual(self.client.get(reverse("members:member_edit", args=[m.pk])).status_code, 200)
        pub_u = User.objects.create_user(username="sec_pub", password=None)
        pub_lib = Library.objects.create(
            user=pub_u, library_name="Sec Pub", institute_name="Sec Pub",
            institute_type="government_rural", institute_email="secpub@example.com",
            address="Road", district="Alipurduar", state="WB", country="India",
        )
        pub_lib.rules.is_setup_complete = True
        pub_lib.rules.save()
        gm = Member.objects.create(
            owner=pub_u, role="general", member_id="GEN-EDIT-1",
            first_name="Rina", last_name="Sen", email="genedit@example.com",
            phone="9876500010", date_of_birth=date(1992, 5, 5), gender="F",
            academic_notes="[Rural] Note",
        )
        self.client.force_login(pub_u)
        self.assertEqual(self.client.get(reverse("members:member_edit", args=[gm.pk])).status_code, 200)

        # 7. finance audit_log & receipt with fine=None (orphaned snapshot) MUST render 200
        from finance.models import Payment
        pay = Payment.objects.create(
            library=lib, fine=None, amount=Decimal("25.00"),
            method="cash", status=Payment.STATUS_SUCCESS,
            receipt_number="RCT-ORPHAN-1", member_name="Test Orphan",
            member_id_snapshot="SEC-STU-1", book_title="Sec Book",
            transaction_id_snapshot="TXN-1", fine_id_snapshot="FN-1",
        )
        self.client.force_login(admin_user)
        self.assertEqual(self.client.get(reverse("finance:audit_log")).status_code, 200)
        self.assertEqual(self.client.get(reverse("finance:payment_receipt", args=[pay.pk])).status_code, 200)

    def test_member_add_active_only_and_edit_status_transitions(self):
        admin_user = User.objects.create_user(username="stat_lib", password=None)
        lib = Library.objects.create(
            user=admin_user, library_name="Status Library", institute_name="Status Inst",
            institute_type="Institution", institute_email="stat@example.com",
            address="Road", district="Alipurduar", state="WB", country="India",
        )
        lib.rules.is_setup_complete = True
        lib.rules.save()
        self.client.force_login(admin_user)

        # Add page omits the Status dropdown (new Teacher/Student/General members start Active automatically)
        add_html = self.client.get(reverse("members:member_add")).content.decode("utf-8")
        self.assertNotIn('<select id="status"', add_html)
        self.assertNotIn('<option value="inactive"', add_html)
        self.assertNotIn('<option value="passout"', add_html)
        self.assertNotIn('<option value="retired"', add_html)

        # ── Part A: Student status transitions (Active / Inactive / Pass Out) ──
        stu_payload = {
            "role": "student",
            "first_name": "Rohan",
            "last_name": "Roy",
            "email": "rohan.stu@example.com",
            "phone": "9876543219",
            "date_of_birth": "2004-03-01",
            "gender": "M",
            "new_department": "Physics",
            "new_course": "B.Sc",
            "roll_number": "PHY01",
            "admission_year": "2024",
        }
        bad_stu = self.client.post(reverse("members:member_add"), {**stu_payload, "status": "passout"})
        self.assertEqual(bad_stu.status_code, 200)
        self.assertFalse(Member.objects.filter(owner=admin_user, email="rohan.stu@example.com").exists())

        ok_stu = self.client.post(reverse("members:member_add"), stu_payload)
        stu = Member.objects.get(owner=admin_user, email="rohan.stu@example.com")
        self.assertEqual(stu.status, "active")
        self.assertRedirects(ok_stu, reverse("members:member_detail", args=[stu.pk]))

        stu_edit_active = self.client.get(reverse("members:member_edit", args=[stu.pk])).content.decode("utf-8")
        self.assertNotIn('<option value="active"', stu_edit_active)
        self.assertIn('<option value="inactive"', stu_edit_active)
        self.assertIn('<option value="passout"', stu_edit_active)
        self.assertNotIn('<option value="retired"', stu_edit_active)

        stu_keep = {
            "role": "student",
            "first_name": "Rohan",
            "last_name": "Roy",
            "email": "rohan.stu@example.com",
            "phone": "9876543219",
            "date_of_birth": "2004-03-01",
            "gender": "M",
            "department": stu.department_id,
            "course": stu.course_id,
            "roll_number": "PHY01",
            "admission_year": "2024",
        }
        self.client.post(reverse("members:member_edit", args=[stu.pk]), {**stu_keep, "status": "inactive"})
        stu.refresh_from_db()
        self.assertEqual(stu.status, "inactive")

        self.client.post(reverse("members:member_edit", args=[stu.pk]), {**stu_keep, "status": "passout"})
        stu.refresh_from_db()
        self.assertEqual(stu.status, "passout")

        self.client.post(reverse("members:member_edit", args=[stu.pk]), {**stu_keep, "status": "active"})
        stu.refresh_from_db()
        self.assertEqual(stu.status, "active")

        # ── Part B: Teacher status transitions (Active / Inactive / Retired), reasons, leave & clearance ──
        base_payload = {
            "role": "teacher",
            "first_name": "Ananya",
            "last_name": "Sen",
            "email": "ananya@example.com",
            "phone": "9876543210",
            "date_of_birth": "1990-02-01",
            "gender": "F",
            "department": stu.department_id,
        }
        ok_add = self.client.post(reverse("members:member_add"), {**base_payload, "status": "active"})
        m = Member.objects.get(owner=admin_user, email="ananya@example.com")
        self.assertRedirects(ok_add, reverse("members:member_detail", args=[m.pk]))
        self.assertEqual(m.status, "active")

        # Teacher edit shows ONLY Inactive and Retired options (never Pass Out)
        edit_active_html = self.client.get(reverse("members:member_edit", args=[m.pk])).content.decode("utf-8")
        self.assertNotIn('<option value="active"', edit_active_html)
        self.assertIn('<option value="inactive"', edit_active_html)
        self.assertIn('<option value="retired"', edit_active_html)
        self.assertNotIn('<option value="passout"', edit_active_html)

        keep_payload = {
            "role": "teacher",
            "first_name": "Ananya",
            "last_name": "Sen",
            "email": "ananya@example.com",
            "phone": "9876543211",
            "date_of_birth": "1990-02-01",
            "gender": "F",
            "department": stu.department_id,
            "status": "",
        }
        self.client.post(reverse("members:member_edit", args=[m.pk]), keep_payload)
        m.refresh_from_db()
        self.assertEqual(m.status, "active")
        self.assertEqual(m.phone, "9876543211")

        # Marking teacher Inactive without reason fails
        no_reason_resp = self.client.post(
            reverse("members:member_edit", args=[m.pk]),
            {**keep_payload, "status": "inactive"},
        )
        self.assertEqual(no_reason_resp.status_code, 200)
        m.refresh_from_db()
        self.assertEqual(m.status, "active")

        # Marking teacher Inactive (On Leave) without leave_days fails
        no_days_resp = self.client.post(
            reverse("members:member_edit", args=[m.pk]),
            {**keep_payload, "status": "inactive", "inactive_reason_type": "on_leave"},
        )
        self.assertEqual(no_days_resp.status_code, 200)
        m.refresh_from_db()
        self.assertEqual(m.status, "active")

        # Marking teacher Inactive (On Leave) with 10 days succeeds
        self.client.post(
            reverse("members:member_edit", args=[m.pk]),
            {**keep_payload, "status": "inactive", "inactive_reason_type": "on_leave", "leave_days": "10"},
        )
        m.refresh_from_db()
        self.assertEqual(m.status, "inactive")
        self.assertEqual(m.inactive_reason_type, "on_leave")
        self.assertEqual(m.leave_days, 10)

        # Adding 5 extra leave days via teacher_add_leave updates leave_days to 15
        self.client.post(reverse("members:teacher_add_leave", args=[m.pk]), {"additional_days": "5"})
        m.refresh_from_db()
        self.assertEqual(m.leave_days, 15)

        # Active Teachers vs Inactive & Retired Teachers lists are strictly separated
        active_teachers_resp = self.client.get(reverse("members:teachers_active"))
        self.assertEqual(active_teachers_resp.context["total_count"], 0)
        self.assertIn("No Active Teachers Found", active_teachers_resp.content.decode("utf-8"))
        inact_ret_resp = self.client.get(reverse("members:teachers_inactive_retired"))
        self.assertEqual(inact_ret_resp.context["total_count"], 1)
        inact_ret_html = inact_ret_resp.content.decode("utf-8")
        self.assertIn("Ananya Sen", inact_ret_html)
        self.assertIn("On Leave", inact_ret_html)
        self.assertIn("15 days", inact_ret_html)

        # Marking teacher Transferred is BLOCKED without Library Clearance (especially with active loan)
        from books.models import Book
        from transactions.models import Transaction
        tb = Book.objects.create(owner=admin_user, isbn="TCH-CLR-1", title="Faculty Reference", author="Author")
        t_txn = Transaction.objects.create(
            library=lib, member=m, book=tb,
            issue_date=date.today() - timedelta(days=5),
            due_date=date.today() + timedelta(days=5),
            status=Transaction.STATUS_ISSUED,
        )
        blocked_transfer = self.client.post(
            reverse("members:member_edit", args=[m.pk]),
            {**keep_payload, "status": "inactive", "inactive_reason_type": "transferred"},
        )
        self.assertEqual(blocked_transfer.status_code, 200)
        m.refresh_from_db()
        self.assertEqual(m.inactive_reason_type, "on_leave")

        # Issue clearance preflight is also blocked while book is unreturned
        clr_blocked = self.client.post(
            reverse("members:issue_clearance", args=[m.pk]),
            data='{"confirm": false}',
            content_type="application/json",
        )
        self.assertEqual(clr_blocked.status_code, 400)

        # Return book -> complete library clearance as Transferred -> teacher becomes Inactive (Transferred) & cleared
        t_txn.status = Transaction.STATUS_RETURNED
        t_txn.save(update_fields=["status"])
        clr_ok = self.client.post(
            reverse("members:issue_clearance", args=[m.pk]),
            data='{"confirm": true, "target_status": "transferred"}',
            content_type="application/json",
        )
        self.assertEqual(clr_ok.status_code, 200)
        m.refresh_from_db()
        self.assertEqual(m.clearance_status, "cleared")
        self.assertEqual(m.status, "inactive")
        self.assertEqual(m.inactive_reason_type, "transferred")

        # Inactive -> Retired works and appears on Inactive & Retired Teachers list (not Active Teachers)
        self.client.post(reverse("members:member_edit", args=[m.pk]), {**keep_payload, "status": "retired"})
        m.refresh_from_db()
        self.assertEqual(m.status, "retired")
        self.assertIsNotNone(m.retired_at)
        edit_retired_html = self.client.get(reverse("members:member_edit", args=[m.pk])).content.decode("utf-8")
        self.assertIn('<option value="active"', edit_retired_html)
        self.assertIn('<option value="inactive"', edit_retired_html)
        self.assertNotIn('<option value="retired"', edit_retired_html)
        self.assertNotIn('<option value="passout"', edit_retired_html)

        inact_ret_html2 = self.client.get(reverse("members:teachers_inactive_retired")).content.decode("utf-8")
        self.assertIn("Ananya Sen", inact_ret_html2)
        self.assertIn("Retired", inact_ret_html2)

        # Retired -> Active returns teacher to Active Teachers list
        self.client.post(reverse("members:member_edit", args=[m.pk]), {**keep_payload, "status": "active"})
        m.refresh_from_db()
        self.assertEqual(m.status, "active")
        act_after = self.client.get(reverse("members:teachers_active"))
        self.assertEqual(act_after.context["total_count"], 1)
        self.assertIn("Ananya Sen", act_after.content.decode("utf-8"))
        inact_after = self.client.get(reverse("members:teachers_inactive_retired"))
        self.assertEqual(inact_after.context["total_count"], 0)
        self.assertIn("No Inactive or Retired Teachers Found", inact_after.content.decode("utf-8"))

    def test_settings_hides_change_password_for_otp_accounts(self):
        admin_user = User.objects.create_user(username="cfg_lib", password=None)
        lib = Library.objects.create(
            user=admin_user, library_name="Cfg Library", institute_name="Cfg Inst",
            institute_type="public_library", institute_email="cfg@example.com",
            address="Road", district="Alipurduar", state="WB", country="India",
        )
        lib.rules.is_setup_complete = True
        lib.rules.save()
        self.client.force_login(admin_user)

        settings_html = self.client.get(reverse("accounts:settings")).content.decode("utf-8")
        self.assertNotIn("Change Password", settings_html)
        self.assertNotIn('name="current_password"', settings_html)
        self.assertNotIn('name="new_password"', settings_html)
        self.assertNotIn('name="confirm_password"', settings_html)

        resp = self.client.post(reverse("accounts:settings"), {
            "form_type": "security",
            "login_email_notification": "on",
            "failed_login_attempts_limit": "5",
            "new_password": "ShouldNotBeSet123!",
            "confirm_password": "ShouldNotBeSet123!",
        })
        self.assertRedirects(resp, reverse("accounts:settings"))
        admin_user.refresh_from_db()
        self.assertFalse(admin_user.has_usable_password())

    def test_library_code_cannot_be_regenerated_or_changed_once_generated(self):
        admin_user = User.objects.create_user(username="imm_lib", password=None)
        lib = Library.objects.create(
            user=admin_user, library_name="Imm Library", institute_name="Imm Inst",
            institute_type="public_library", institute_email="imm@example.com",
            address="Road", district="Alipurduar", state="WB", country="India",
        )
        original_code = lib.library_code
        self.assertTrue(original_code.startswith("DG-"))

        # ORM save must preserve existing library_code
        lib.library_code = "DG-ZZZZ"
        lib.save()
        lib.refresh_from_db()
        self.assertEqual(lib.library_code, original_code)

        self.client.force_login(admin_user)

        # Setup page must not render a regenerate button, and setup POST must not alter code
        setup_html = self.client.get(reverse("accounts:library_setup")).content.decode("utf-8")
        self.assertNotIn("regenBtn", setup_html)
        setup_resp = self.client.post(reverse("accounts:library_setup"), {
            "library_code": "DG-9999",
            "timezone": "Asia/Kolkata",
            "max_books_per_member": "4",
            "late_fine": "5",
            "working_days": "Mon,Tue,Wed,Thu,Fri",
        })
        self.assertRedirects(setup_resp, "/authentication/admin_dashboard/", fetch_redirect_response=False)
        lib.refresh_from_db()
        self.assertEqual(lib.library_code, original_code)

        # Regen endpoint must reject with 403 once generated
        regen_resp = self.client.post(reverse("accounts:regen_code"), {"persist": "1"})
        self.assertEqual(regen_resp.status_code, 403)
        self.assertFalse(regen_resp.json()["ok"])
        lib.refresh_from_db()
        self.assertEqual(lib.library_code, original_code)

        # Settings page must not render regenerate button or JS
        settings_html = self.client.get(reverse("accounts:settings")).content.decode("utf-8")
        self.assertNotIn("regen-code-btn", settings_html)
        self.assertIn("Permanent", settings_html)

    def test_decimal_loan_period_settings_and_subday_overdue(self):
        from datetime import timedelta
        from decimal import Decimal
        from django.utils import timezone
        from books.models import Book, BookCopy
        from members.models import Member
        from transactions.models import Transaction, compute_due_schedule

        admin_user = User.objects.create_user(username="dec_lib", password=None)
        lib = Library.objects.create(
            user=admin_user, library_name="Dec Library", institute_name="Dec Inst",
            institute_type="public_library", institute_email="dec@example.com",
            address="Road", district="Alipurduar", state="WB", country="India",
        )
        lib.rules.is_setup_complete = True
        lib.rules.save()
        self.client.force_login(admin_user)

        # Save 0.5 days via settings POST
        resp_half = self.client.post(reverse("accounts:settings"), {
            "form_type": "fine",
            "max_books_per_member": "3",
            "loan_period_days": "0.5",
            "renewal_limit": "1",
            "grace_period_days": "0",
            "fine_per_day": "5",
        })
        self.assertRedirects(resp_half, reverse("accounts:settings"))
        lib.rules.refresh_from_db()
        self.assertEqual(lib.rules.borrowing_period, Decimal("0.5000"))
        self.assertEqual(lib.rules.borrowing_period_display, "0.5")

        # Save 0.0006 days via settings POST
        resp_tiny = self.client.post(reverse("accounts:settings"), {
            "form_type": "fine",
            "max_books_per_member": "3",
            "loan_period_days": "0.0006",
            "renewal_limit": "1",
            "grace_period_days": "0",
            "fine_per_day": "5",
        })
        self.assertRedirects(resp_tiny, reverse("accounts:settings"))
        lib.rules.refresh_from_db()
        self.assertEqual(lib.rules.borrowing_period, Decimal("0.0006"))
        self.assertEqual(lib.rules.borrowing_period_display, "0.0006")

        settings_html = self.client.get(reverse("accounts:settings")).content.decode("utf-8")
        self.assertIn('value="0.0006"', settings_html)
        self.assertIn('step="any"', settings_html)

        # Issue schedule & sub-day overdue detection
        due_date, due_at = compute_due_schedule(timezone.localdate(), lib.rules.borrowing_period)
        self.assertIsNotNone(due_at)
        book = Book.objects.create(
            owner=admin_user, title="Decimal Book", author="Author",
            total_copies=1, available_copies=1,
        )
        copy = BookCopy.objects.create(book=book, copy_id="DEC-C1", status=BookCopy.Status.BORROWED)
        member = Member.objects.create(
            owner=admin_user, first_name="Test", last_name="Reader",
            email="reader@example.com", role="general", member_id="DEC-MEM-1",
            phone="9876500099", date_of_birth=timezone.localdate().replace(year=1995),
            gender="M", status="active",
        )
        txn = Transaction.objects.create(
            library=lib, member=member, book=book, book_copy=copy,
            issue_date=timezone.localdate(), due_date=due_date,
            due_at=timezone.now() - timedelta(seconds=10),
            loan_duration_days=lib.rules.borrowing_period,
            status=Transaction.STATUS_ISSUED,
        )
        self.assertTrue(txn.is_overdue)
        self.assertEqual(txn.overdue_days, 1)
        Transaction.sync_overdue_for_library(lib)
        txn.refresh_from_db()
        self.assertEqual(txn.status, Transaction.STATUS_OVERDUE)

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_shared_email_across_libraries_but_unique_within_same_library(self, _mock_send):
        from members.forms import GeneralMemberForm, parse_member_import_rows
        from members.models import Member
        from portal.services import provision_portal_account

        shared_email = "shared.person@example.com"

        def _signup_library(lib_name, admin_name):
            r1 = self.client.post(reverse("accounts:signup"), {
                "action": "send_otp",
                "library_name": lib_name,
                "institute_name": f"{lib_name} Campus",
                "institute_type": "public_library",
                "institute_email": shared_email,
                "phone_number": "9876543210",
                "address": "Main Rd",
                "district": "Alipurduar",
                "state": "West Bengal",
                "country": "India",
                "admin_full_name": admin_name,
                "declaration_terms": "accepted",
                "declaration_privacy": "accepted",
                "declaration_authority": "accepted",
                "library_logo": _make_logo_upload(f"{lib_name}.png"),
            })
            self.assertEqual(r1.status_code, 200)
            otp_code = _extract_otp(mail.outbox[-1])
            r2 = self.client.post(reverse("accounts:signup"), {
                "action": "verify_otp",
                "otp_code": otp_code,
            })
            self.assertRedirects(r2, reverse("accounts:admin_signin"), fetch_redirect_response=False)

        # 1. Two separate libraries/admins can register with the exact same email
        _signup_library("Alpha Library", "Admin Alpha")
        _signup_library("Beta Library", "Admin Beta")
        libs = Library.objects.filter(institute_email=shared_email).order_by("pk")
        self.assertEqual(libs.count(), 2)
        lib_a, lib_b = libs[0], libs[1]
        self.assertNotEqual(lib_a.user.username, lib_b.user.username)
        self.assertNotEqual(lib_a.library_code, lib_b.library_code)

        # Both admins can sign in using their respective Admin User IDs
        self.client.post(reverse("accounts:admin_signin"), {"action": "send_otp", "username": lib_b.user.username})
        otp_b = _extract_otp(mail.outbox[-1])
        login_b = self.client.post(reverse("accounts:admin_signin"), {"action": "verify_otp", "otp_code": otp_b})
        self.assertRedirects(login_b, "/authentication/admin_dashboard/", fetch_redirect_response=False)
        self.client.post(reverse("accounts:signout"))

        # Shared admin email signs in via OTP and opens Library Selector for Alpha / Beta Library
        mail.outbox.clear()
        self.client.post(reverse("accounts:admin_signin"), {"action": "send_otp", "username": shared_email})
        self.assertEqual(len(mail.outbox), 1)
        otp_shared_adm = _extract_otp(mail.outbox[-1])
        verify_shared = self.client.post(
            reverse("accounts:admin_signin"),
            {"action": "verify_otp", "otp_code": otp_shared_adm},
        )
        self.assertRedirects(verify_shared, reverse("accounts:select_library"), fetch_redirect_response=False)
        sel_adm_page = self.client.get(reverse("accounts:select_library"))
        self.assertEqual(sel_adm_page.status_code, 200)
        sel_adm_html = sel_adm_page.content.decode("utf-8")
        self.assertIn("Alpha Library", sel_adm_html)
        self.assertIn("Beta Library", sel_adm_html)
        choose_alpha = self.client.post(reverse("accounts:select_library"), {"library_id": str(lib_a.pk)})
        self.assertRedirects(choose_alpha, "/authentication/admin_dashboard/", fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), lib_a.user_id)
        self.client.post(reverse("accounts:signout"))
        from django.core.cache import cache
        cache.clear()

        # 2. Same email can be used for members across different libraries (e.g., Lib A & Lib B)
        member_email = "multi.lib.student@example.com"
        m_a = Member.objects.create(
            owner=lib_a.user, role="general", member_id="LIBA-MEM-1",
            first_name="Riya", last_name="Das", email=member_email,
            phone="9876501111", date_of_birth=date(2001, 2, 2), gender="F",
        )
        m_b = Member.objects.create(
            owner=lib_b.user, role="general", member_id="LIBB-MEM-1",
            first_name="Riya", last_name="Das", email=member_email,
            phone="9876501111", date_of_birth=date(2001, 2, 2), gender="F",
        )
        u_a, _, _ = provision_portal_account(m_a, library=lib_a, send_email=False)
        u_b, _, _ = provision_portal_account(m_b, library=lib_b, send_email=False)
        self.assertIsNotNone(u_a)
        self.assertIsNotNone(u_b)
        self.assertNotEqual(u_a.username, u_b.username)

        # Sign in by User ID works unambiguously even when email is shared across libraries
        self.client.post(reverse("accounts:signin"), {"action": "send_otp", "username": u_b.username})
        otp_u = _extract_otp(mail.outbox[-1])
        resp_u = self.client.post(reverse("accounts:signin"), {"action": "verify_otp", "otp_code": otp_u})
        self.assertRedirects(resp_u, reverse("portal:member_dashboard"), fetch_redirect_response=False)

        # 3. Within the SAME library, two accounts cannot share an email
        dup_member_form = GeneralMemberForm(
            data={
                "first_name": "Another", "last_name": "User",
                "email": member_email, "phone": "9876502222",
                "date_of_birth": "2000-01-01", "gender": "M", "status": "active",
            },
            user=lib_a.user,
        )
        self.assertFalse(dup_member_form.is_valid())
        self.assertIn("email", dup_member_form.errors)

        same_admin_email_form = GeneralMemberForm(
            data={
                "first_name": "AdminDup", "last_name": "User",
                "email": shared_email, "phone": "9876503333",
                "date_of_birth": "2000-01-01", "gender": "M", "status": "active",
            },
            user=lib_a.user,
        )
        self.assertFalse(same_admin_email_form.is_valid())
        self.assertIn("email", same_admin_email_form.errors)

        # Bulk import marks same-library member/admin email as duplicate, but accepts other-library email
        from django.core.files.uploadedfile import SimpleUploadedFile
        csv_file = SimpleUploadedFile(
            "members.csv",
            (
                "First Name,Last Name,Email,Phone,Date of Birth,Gender,Role\n"
                f"Dup,Mem,{member_email},9876504444,2000-01-01,M,general\n"
                f"Dup,Adm,{shared_email},9876505555,2000-01-01,M,general\n"
            ).encode("utf-8"),
            content_type="text/csv",
        )
        parsed = parse_member_import_rows(csv_file, lib_a.user, default_role="general")
        self.assertTrue(all(row["status"] == "duplicate" for row in parsed))

    def test_admin_settings_subscription_and_plan_features_are_read_only(self):
        from subscriptions.models import Plan, Subscription
        from django.utils import timezone
        from datetime import timedelta

        admin_user = User.objects.create_user(username="sub_ro_admin", password=None)
        lib = Library.objects.create(
            user=admin_user, library_name="Sub ReadOnly Library", institute_name="Sub RO Inst",
            institute_type="public_library", institute_email="subro@example.com",
            address="Road", district="Alipurduar", state="WB", country="India",
        )
        lib.rules.is_setup_complete = True
        lib.rules.save()
        self.client.force_login(admin_user)
        plan = Plan.objects.create(
            name="Starter Free",
            slug="free",
            tier=Plan.TIER_FREE,
            price=0,
            is_free=True,
            is_active=True,
            is_draft=False,
        )
        sub = Subscription.objects.create(
            library=lib,
            plan=plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=timezone.localdate(),
            expiry_date=timezone.localdate() + timedelta(days=36500),
        )

        resp = self.client.get(reverse("accounts:settings"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("Plan Features", html)
        self.assertNotIn('name="sub_active"', html)
        self.assertNotIn('data-form="subscription"', html)
        self.assertIn(reverse("subscriptions:plans"), html)
        self.assertIn(reverse("subscriptions:my_subscription"), html)

        post_resp = self.client.post(
            reverse("accounts:settings"),
            {"form_type": "subscription"},
            follow=True,
        )
        self.assertEqual(post_resp.status_code, 200)
        sub.refresh_from_db()
        self.assertEqual(sub.status, Subscription.STATUS_ACTIVE)
        self.assertIn("view-only here", post_resp.content.decode("utf-8"))


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class MultiLibraryEmailLoginTests(TestCase):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.client = Client()
        self.plan, _ = Plan.objects.get_or_create(
            slug="ml-pro-all",
            defaults={
                "name": "ML Pro All",
                "tier": Plan.TIER_PRO,
                "price": 999,
                "is_active": True,
                "is_draft": False,
                "duration_days": 30,
                "allow_student_portal": True,
                "allow_teacher_portal": True,
                "allow_member_portal": True,
            },
        )

    def tearDown(self):
        from django.core.cache import cache

        cache.clear()

    def _create_library(self, suffix, name, *, with_logo=False, institute_type="public_library"):
        admin_user = User.objects.create_user(username=f"ml_adm_{suffix}", password=None)
        logo_bytes = b"FAKEPNG" + suffix.encode("ascii") if with_logo else None
        lib = Library.objects.create(
            user=admin_user,
            library_name=name,
            institute_name=f"{name} Inst",
            institute_type=institute_type,
            institute_email=f"lib_{suffix}@example.com",
            phone_number="9876500001",
            address=f"Road {suffix}",
            district="Alipurduar",
            state="WB",
            country="India",
            library_code=f"LIB-{suffix.upper()}",
            library_logo=logo_bytes,
            library_logo_mime="image/png" if with_logo else None,
        )
        lib.rules.is_setup_complete = True
        lib.rules.save()
        Subscription.objects.create(
            library=lib,
            plan=self.plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )
        return admin_user, lib

    def _create_member(self, lib, *, member_id, email, role="general", status="active", user_active=True, suffix="1"):
        u = User.objects.create_user(
            username=member_id,
            email=email,
            password=None,
            first_name="Aarav",
            last_name=f"M{suffix}",
            is_active=user_active,
        )
        m = Member.objects.create(
            owner=lib.user,
            user=u,
            role=role,
            member_id=member_id,
            first_name="Aarav",
            last_name=f"M{suffix}",
            email=email,
            phone="9876511111",
            date_of_birth=date(1995, 5, 10),
            gender="M",
            status=status,
        )
        return u, m

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_single_library_email_login_skips_selection_screen(self, _mock_mail):
        _, lib1 = self._create_library("single1", "Single Access Library")
        u1, _ = self._create_member(lib1, member_id="SGL-MEM-01", email="single.user@example.com", role="general")

        mail.outbox.clear()
        r_send = self.client.post(
            reverse("accounts:signin"),
            {"action": "send_otp", "username": "single.user@example.com"},
        )
        self.assertEqual(r_send.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        otp = _extract_otp(mail.outbox[0])
        self.assertTrue(otp)

        r_ver = self.client.post(
            reverse("accounts:signin"),
            {"action": "verify_otp", "otp_code": otp},
        )
        self.assertRedirects(r_ver, reverse("portal:member_dashboard"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), u1.pk)
        self.assertNotIn("lib_select_verified", self.client.session)
        self.assertNotIn("auth_verified_email", self.client.session)

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_one_active_and_one_inactive_uses_direct_login(self, _mock_mail):
        _, lib_a = self._create_library("mixA", "Active Mix Library")
        _, lib_b = self._create_library("mixB", "Inactive Mix Library")
        u_a, _ = self._create_member(lib_a, member_id="MIX-A-01", email="mix.user@example.com", status="active", suffix="A")
        self._create_member(lib_b, member_id="MIX-B-01", email="mix.user@example.com", status="inactive", user_active=False, suffix="B")

        mail.outbox.clear()
        self.client.post(reverse("accounts:signin"), {"action": "send_otp", "username": "mix.user@example.com"})
        otp = _extract_otp(mail.outbox[0])
        r_ver = self.client.post(reverse("accounts:signin"), {"action": "verify_otp", "otp_code": otp})
        self.assertRedirects(r_ver, reverse("portal:member_dashboard"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), u_a.pk)

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_multi_library_email_login_two_and_four_libraries_switch_and_isolation(self, _mock_mail):
        _, lib_a = self._create_library("alpha", "Alpha Central Library", with_logo=True)
        _, lib_b = self._create_library("beta", "Beta District Library", with_logo=True, institute_type="college_library")
        _, lib_c = self._create_library("gamma", "Gamma Town Library", with_logo=True)
        _, lib_d = self._create_library("delta", "Delta Heritage Library", with_logo=True)
        _, lib_unauth = self._create_library("unauth", "Unauthorized Vault Library", with_logo=True)

        shared_email = "shared.reader@example.com"
        u_a, _ = self._create_member(lib_a, member_id="ALP-MEM-01", email=shared_email, role="general", suffix="A")
        u_b, _ = self._create_member(lib_b, member_id="BET-TCH-01", email=shared_email, role="teacher", suffix="B")
        self._create_member(lib_c, member_id="GAM-MEM-01", email=shared_email, role="general", suffix="C")
        self._create_member(lib_d, member_id="DEL-MEM-01", email=shared_email, role="general", suffix="D")

        # Initiate Email OTP login — sends 1 OTP without authenticating yet
        mail.outbox.clear()
        r_send = self.client.post(
            reverse("accounts:signin"),
            {"action": "send_otp", "username": shared_email},
        )
        self.assertEqual(r_send.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn("_auth_user_id", self.client.session)

        otp = _extract_otp(mail.outbox[0])
        r_ver = self.client.post(
            reverse("accounts:signin"),
            {"action": "verify_otp", "otp_code": otp},
        )
        self.assertRedirects(r_ver, reverse("accounts:select_library"), fetch_redirect_response=False)
        # User is still NOT logged into any tenant until a library is selected
        self.assertNotIn("_auth_user_id", self.client.session)

        # Render selection page -> displays all 4 authorized libraries, NEVER the unauthorized one
        r_sel = self.client.get(reverse("accounts:select_library"))
        self.assertEqual(r_sel.status_code, 200)
        html = r_sel.content.decode("utf-8")
        self.assertIn("Select Your Library", html)
        self.assertIn("Choose the library you want to access.", html)
        for lib_obj, mid in (
            (lib_a, "ALP-MEM-01"),
            (lib_b, "BET-TCH-01"),
            (lib_c, "GAM-MEM-01"),
            (lib_d, "DEL-MEM-01"),
        ):
            self.assertIn(lib_obj.library_name, html)
            self.assertIn(lib_obj.library_code, html)
            self.assertIn(mid, html)
            self.assertIn(reverse("accounts:select_library_logo", args=[lib_obj.pk]), html)
        self.assertNotIn("Unauthorized Vault Library", html)

        # Authorized library logo serves its own bytes; unauthorized library logo returns 403
        r_logo_a = self.client.get(reverse("accounts:select_library_logo", args=[lib_a.pk]))
        self.assertEqual(r_logo_a.status_code, 200)
        self.assertEqual(r_logo_a.content, b"FAKEPNGalpha")
        r_logo_bad = self.client.get(reverse("accounts:select_library_logo", args=[lib_unauth.pk]))
        self.assertEqual(r_logo_bad.status_code, 403)

        # Forged POST to unauthorized library returns 403 and does NOT authenticate
        r_forged = self.client.post(
            reverse("accounts:select_library"),
            {"action": "select", "library_id": str(lib_unauth.pk)},
        )
        self.assertEqual(r_forged.status_code, 403)
        self.assertNotIn("_auth_user_id", self.client.session)

        # Invalid library_id also returns 403
        r_bad_id = self.client.post(
            reverse("accounts:select_library"),
            {"action": "select", "library_id": "invalid-id"},
        )
        self.assertEqual(r_bad_id.status_code, 403)

        # Select Library A -> routes to general member portal & shows Switch Library option
        r_enter_a = self.client.post(
            reverse("accounts:select_library"),
            {"action": "select", "library_id": str(lib_a.pk)},
        )
        self.assertRedirects(r_enter_a, reverse("portal:member_dashboard"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), u_a.pk)

        r_dash_a = self.client.get(reverse("portal:member_dashboard"))
        self.assertEqual(r_dash_a.status_code, 200)
        dash_a_html = r_dash_a.content.decode("utf-8")
        self.assertIn("Alpha Central Library", dash_a_html)
        self.assertIn(reverse("accounts:select_library"), dash_a_html)
        self.assertEqual(self.client.get(reverse("portal:library_logo")).content, b"FAKEPNGalpha")

        # Attempt forged switch to unauthorized library while authenticated -> 403 & session remains u_a
        r_forged_auth = self.client.post(
            reverse("accounts:select_library"),
            {"action": "select", "library_id": str(lib_unauth.pk)},
        )
        self.assertEqual(r_forged_auth.status_code, 403)
        self.assertEqual(int(self.client.session["_auth_user_id"]), u_a.pk)

        # Switch to Library B (Teacher) -> swaps request.user and tenant isolation completely
        r_switch_b = self.client.post(
            reverse("accounts:select_library"),
            {"action": "select", "library_id": str(lib_b.pk)},
        )
        self.assertRedirects(r_switch_b, reverse("portal:teacher_dashboard"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), u_b.pk)
        r_dash_b = self.client.get(reverse("portal:teacher_dashboard"))
        self.assertEqual(r_dash_b.status_code, 200)
        self.assertIn("Beta District Library", r_dash_b.content.decode("utf-8"))
        self.assertNotIn("Alpha Central Library", r_dash_b.content.decode("utf-8"))
        self.assertEqual(self.client.get(reverse("portal:library_logo")).content, b"FAKEPNGbeta")

        # Logout clears auth_verified_email so select_library redirects back to signin
        self.client.post(reverse("portal:portal_logout"))
        r_after_logout = self.client.get(reverse("accounts:select_library"))
        self.assertRedirects(r_after_logout, reverse("accounts:signin"), fetch_redirect_response=False)

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_expired_selection_and_card_login_and_admin_student_rules_preserved(self, _mock_mail):
        # Unauthenticated direct GET redirects to signin
        self.assertRedirects(
            self.client.get(reverse("accounts:select_library")),
            reverse("accounts:signin"),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            self.client.get(reverse("accounts:select_library_logo", args=[1])).status_code,
            403,
        )

        # Expired verified session redirects safely to signin with error message
        session = self.client.session
        session["lib_select_verified"] = {
            "email": "exp@example.com",
            "allowed_member_ids": [1, 2],
            "allowed_library_ids": [1, 2],
            "remember_me": False,
            "verified_at": "2020-01-01T00:00:00+00:00",
        }
        session.save()
        r_exp = self.client.get(reverse("accounts:select_library"), follow=True)
        self.assertEqual(r_exp.status_code, 200)
        self.assertIn("expired", r_exp.content.decode("utf-8").lower())

        # Card Number / User ID login still logs directly in with no Switch Library session state
        _, lib1 = self._create_library("card1", "Card Direct Library")
        u_card, _ = self._create_member(lib1, member_id="CARD-MEM-77", email="card.shared@example.com", suffix="C1")
        _, lib2 = self._create_library("card2", "Second Library")
        self._create_member(lib2, member_id="CARD-MEM-88", email="card.shared@example.com", suffix="C2")
        self._create_member(lib1, member_id="STU-CARD-99", email="stu.only@example.com", role="student", suffix="S1")

        # Card Number login skips selection screen even though email belongs to 2 libraries
        mail.outbox.clear()
        self.client.post(reverse("accounts:signin"), {"action": "send_otp", "username": "CARD-MEM-77"})
        self.assertEqual(len(mail.outbox), 1)
        r_card_ver = self.client.post(
            reverse("accounts:signin"),
            {"action": "verify_otp", "otp_code": _extract_otp(mail.outbox[0])},
        )
        self.assertRedirects(r_card_ver, reverse("portal:member_dashboard"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), u_card.pk)
        self.client.post(reverse("portal:portal_logout"))

        # Admin email on Member Sign In & Member email on Admin Sign In remain blocked cleanly (zero OTPs sent)
        mail.outbox.clear()
        self.client.post(reverse("accounts:signin"), {"action": "send_otp", "username": "lib_card1@example.com"})
        self.client.post(reverse("accounts:admin_signin"), {"action": "send_otp", "username": "card.shared@example.com"})
        self.assertEqual(len(mail.outbox), 0)

        # Sign-In page displays clear guide covering Students, Teachers, and General Members
        signin_html = self.client.get(reverse("accounts:signin")).content.decode("utf-8")
        self.assertIn("Sign-In Instructions", signin_html)
        self.assertIn("Student ID", signin_html)
        self.assertIn("Teacher ID", signin_html)
        self.assertIn("Member ID", signin_html)
        self.assertIn("Registered Email", signin_html)

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_student_email_single_and_multi_library_selection(self, _mock_mail):
        _, lib1 = self._create_library("stulib1", "Lakeside School Library", institute_type="college_library")
        self._create_member(lib1, member_id="STU-CARD-99", email="stu.only@example.com", role="student", suffix="S1")

        # Single-library Student Email login logs straight into Student Dashboard
        mail.outbox.clear()
        self.client.post(reverse("accounts:signin"), {"action": "send_otp", "username": "stu.only@example.com"})
        self.assertEqual(len(mail.outbox), 1)
        r_stu_single = self.client.post(
            reverse("accounts:signin"),
            {"action": "verify_otp", "otp_code": _extract_otp(mail.outbox[0])},
        )
        self.assertRedirects(r_stu_single, reverse("portal:student_dashboard"), fetch_redirect_response=False)
        self.client.post(reverse("portal:portal_logout"))

        # Multi-library Student Email login opens Select Your Library and routes to Student Dashboard
        _, inst1 = self._create_library("insts1", "Sunrise College Library", institute_type="college_library")
        _, inst2 = self._create_library("insts2", "Riverbend School Library", institute_type="college_library")
        u_s1, _ = self._create_member(inst1, member_id="SUN-STU-01", email="stu.multi@example.com", role="student", suffix="SM1")
        u_s2, _ = self._create_member(inst2, member_id="RIV-STU-01", email="stu.multi@example.com", role="student", suffix="SM2")

        mail.outbox.clear()
        self.client.post(reverse("accounts:signin"), {"action": "send_otp", "username": "stu.multi@example.com"})
        self.assertEqual(len(mail.outbox), 1)
        r_stu_multi = self.client.post(
            reverse("accounts:signin"),
            {"action": "verify_otp", "otp_code": _extract_otp(mail.outbox[0])},
        )
        self.assertRedirects(r_stu_multi, reverse("accounts:select_library"), fetch_redirect_response=False)
        sel_html = self.client.get(reverse("accounts:select_library")).content.decode("utf-8")
        self.assertIn("Sunrise College Library", sel_html)
        self.assertIn("Riverbend School Library", sel_html)
        self.assertIn("SUN-STU-01", sel_html)
        self.assertIn("RIV-STU-01", sel_html)

        r_enter_s2 = self.client.post(
            reverse("accounts:select_library"),
            {"action": "select", "library_id": str(inst2.pk)},
        )
        self.assertRedirects(r_enter_s2, reverse("portal:student_dashboard"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), u_s2.pk)
        r_switch_s1 = self.client.post(
            reverse("accounts:select_library"),
            {"action": "select", "library_id": str(inst1.pk)},
        )
        self.assertRedirects(r_switch_s1, reverse("portal:student_dashboard"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), u_s1.pk)

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_same_college_cannot_share_email_between_teacher_and_student(self, _mock_mail):
        from django.core.exceptions import ValidationError
        from django.core.files.uploadedfile import SimpleUploadedFile
        from members.forms import StudentMemberForm, TeacherMemberForm, parse_member_import_rows

        _, col_a = self._create_library("cola", "College A", institute_type="college_library")
        _, col_b = self._create_library("colb", "College B", institute_type="college_library")

        shared_email = "person.role@college.edu"

        # Create a Teacher in College A with shared_email
        self._create_member(
            col_a,
            member_id="COLA-TCH-01",
            email=shared_email,
            role="teacher",
            suffix="TA",
        )

        # 1. Creating a Student with the same email (even mixed case) in College A MUST fail via StudentMemberForm
        stu_dup_form = StudentMemberForm(
            data={
                "first_name": "Ritu",
                "last_name": "Pal",
                "email": "Person.Role@College.EDU",
                "phone": "9876543210",
                "date_of_birth": "2004-05-05",
                "gender": "F",
                "new_department": "Physics",
                "new_course": "B.Sc",
                "new_year": "1st Year",
                "roll_number": "PHY-101",
                "admission_year": "2025",
                "status": "active",
            },
            user=col_a.user,
        )
        self.assertFalse(stu_dup_form.is_valid())
        self.assertIn("email", stu_dup_form.errors)

        # 2. Direct model validation (Member.clean) also rejects Student/Teacher email collision in College A
        stu_model = Member(
            owner=col_a.user,
            role="student",
            first_name="Ritu",
            last_name="Pal",
            email="PERSON.ROLE@college.edu",
            phone="9876543210",
            date_of_birth=date(2004, 5, 5),
            gender="F",
        )
        with self.assertRaises(ValidationError) as ctx:
            stu_model.clean()
        self.assertIn("email", ctx.exception.message_dict)

        # 3. Bulk CSV import in College A marks a Student row with that Teacher's email as duplicate
        csv_dup = SimpleUploadedFile(
            "members.csv",
            (
                "First Name,Last Name,Email,Phone,Date of Birth,Gender,Role,Department,Course,Academic Year,Roll Number,Admission Year\n"
                f"Ritu,Pal,{shared_email},9876543210,2004-05-05,F,student,Physics,B.Sc,1st Year,PHY-101,2025\n"
            ).encode("utf-8"),
            content_type="text/csv",
        )
        parsed = parse_member_import_rows(csv_dup, col_a.user, default_role="student")
        self.assertEqual(parsed[0]["status"], "duplicate")

        # 4. Inversely, once College B has a Student with email2, College B cannot add a Teacher with email2
        email2 = "reverse.role@college.edu"
        self._create_member(col_b, member_id="COLB-STU-01", email=email2, role="student", suffix="SB")
        tch_dup_form = TeacherMemberForm(
            data={
                "first_name": "Prof",
                "last_name": "Sen",
                "email": "REVERSE.ROLE@COLLEGE.EDU",
                "phone": "9876543299",
                "date_of_birth": "1982-02-02",
                "gender": "M",
                "new_department": "Math",
                "status": "active",
            },
            user=col_b.user,
        )
        self.assertFalse(tch_dup_form.is_valid())
        self.assertIn("email", tch_dup_form.errors)

        # 5. Across DIFFERENT colleges, Teacher in College A and Student in College B MAY share email + use Select Your Library
        u_stu_b, _ = self._create_member(col_b, member_id="COLB-STU-02", email=shared_email, role="student", suffix="SCB")
        mail.outbox.clear()
        self.client.post(reverse("accounts:signin"), {"action": "send_otp", "username": shared_email})
        self.assertEqual(len(mail.outbox), 1)
        r_ver = self.client.post(
            reverse("accounts:signin"),
            {"action": "verify_otp", "otp_code": _extract_otp(mail.outbox[0])},
        )
        self.assertRedirects(r_ver, reverse("accounts:select_library"), fetch_redirect_response=False)
        sel_html = self.client.get(reverse("accounts:select_library")).content.decode("utf-8")
        self.assertIn("College A", sel_html)
        self.assertIn("College B", sel_html)
        r_b = self.client.post(reverse("accounts:select_library"), {"action": "select", "library_id": str(col_b.pk)})
        self.assertRedirects(r_b, reverse("portal:student_dashboard"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), u_stu_b.pk)

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_otp_alert_single_name_only_and_logout_toast_not_stuck_on_signin(self, _mock_mail):
        _, lib = self._create_library("notif1", "Clean Alert Library", institute_type="college_library")
        user_obj, _ = self._create_member(
            lib,
            member_id="CLN-STU-01",
            email="clean.student@example.com",
            role="student",
            suffix="Clean",
        )

        # 1. Send OTP -> single OTP banner with owner's name, NO duplicate green/blue alerts, NO email address shown
        mail.outbox.clear()
        r_send = self.client.post(
            reverse("accounts:signin"),
            {"action": "send_otp", "username": "CLN-STU-01"},
        )
        self.assertEqual(r_send.status_code, 200)
        html_send = r_send.content.decode("utf-8")
        self.assertEqual(html_send.count("6-digit OTP"), 1)
        self.assertIn("Aarav MClean", html_send)
        self.assertNotIn("clean.student@example.com", html_send)
        self.assertNotIn("cl***", html_send)
        self.assertNotIn("A 6-digit login OTP has been sent to", html_send)

        # Verify OTP -> enter portal -> portal alert carries data-auto-dismiss="4000"
        otp = _extract_otp(mail.outbox[0])
        r_ver = self.client.post(
            reverse("accounts:signin"),
            {"action": "verify_otp", "otp_code": otp},
            follow=True,
        )
        self.assertEqual(r_ver.status_code, 200)
        self.assertEqual(int(self.client.session["_auth_user_id"]), user_obj.pk)
        self.assertIn('data-auto-dismiss="4000"', r_ver.content.decode("utf-8"))

        # Logout -> redirected to Home which consumes the logout message cleanly for auto-dismissing toast
        r_out = self.client.post(reverse("portal:portal_logout"), follow=True)
        self.assertEqual(r_out.status_code, 200)
        out_html = r_out.content.decode("utf-8")
        self.assertIn("dgPublicMessageQueue", out_html)
        self.assertIn("Signed out of portal.", out_html)

        # Visiting Sign In immediately afterward has NO leftover logout alert stuck on screen
        r_signin_after = self.client.get(reverse("accounts:signin"))
        self.assertNotIn("Signed out of portal.", r_signin_after.content.decode("utf-8"))



