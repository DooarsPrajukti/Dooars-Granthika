from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Library
from books.models import Book, BookCopy
from core import email_service
from members.models import Member
from subscriptions.features import library_has_feature, role_has_portal_access
from subscriptions.models import Plan, Subscription
from superuser.forms import PlanForm
from transactions.models import Transaction
from .models import BookPreBooking, Classroom, ClassroomEnrollment, PortalNotification, QRIssueDesk, StudyMaterial
from .services import notify_next_prebooking_for_book, provision_portal_account
from decimal import Decimal
from django.utils import timezone
from members.models import MemberRenewalRequest
from members.renewal_service import add_calendar_months
from members.renewal_service import approve_membership_renewal


def _sync_send_basic_email(subject, plain_message, html_message, recipient):
    """Run email sending synchronously in tests so mail.outbox captures messages deterministically."""
    email_service._send_email_task(subject, plain_message, html_message, recipient)
    return True


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    SECURE_SSL_REDIRECT=False,
)
class PortalAndSubscriptionWorkflowTests(TestCase):
    def setUp(self):
        self.basic_plan = Plan.objects.create(
            name="Basic",
            slug="basic",
            tier=Plan.TIER_BASIC,
            price=499,
            duration_days=30,
            is_active=True,
            is_draft=False,
        )
        self.pro_plan = Plan.objects.create(
            name="Pro Campus",
            slug="pro",
            tier=Plan.TIER_PRO,
            price=1499,
            duration_days=30,
            is_active=True,
            is_draft=False,
            allow_student_portal=True,
            allow_teacher_portal=True,
            allow_member_portal=True,
            allow_advance_booking=True,
        )

        # Institution library (Pro plan)
        self.inst_admin = User.objects.create_user(username="inst_admin", password="Password123!")
        self.inst_lib = Library.objects.create(
            user=self.inst_admin,
            library_name="Dooars College Library",
            institute_name="Dooars College",
            institute_type="Institution",
            institute_email="inst@example.com",
            address="Main Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        Subscription.objects.create(
            library=self.inst_lib,
            plan=self.pro_plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )

        # Rural public library (Pro plan)
        self.rural_admin = User.objects.create_user(username="rural_admin", password="Password123!")
        self.rural_lib = Library.objects.create(
            user=self.rural_admin,
            library_name="Falakata Rural Library",
            institute_name="Falakata Gramin Pathagar",
            institute_type="government_rural",
            institute_email="rural@example.com",
            address="Station Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        Subscription.objects.create(
            library=self.rural_lib,
            plan=self.pro_plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )

        # Urban public library (Basic plan — portals off)
        self.urban_admin = User.objects.create_user(username="urban_admin", password="Password123!")
        self.urban_lib = Library.objects.create(
            user=self.urban_admin,
            library_name="Siliguri Town Library",
            institute_name="Siliguri Municipal Library",
            institute_type="government_urban",
            institute_email="urban@example.com",
            address="Hill Cart Road",
            district="Darjeeling",
            state="WB",
            country="India",
        )
        Subscription.objects.create(
            library=self.urban_lib,
            plan=self.basic_plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )

    def test_basic_plan_disables_portals_and_superuser_form_toggles_them(self):
        self.assertFalse(self.basic_plan.allow_student_portal)
        self.assertFalse(self.basic_plan.allow_teacher_portal)
        self.assertFalse(self.basic_plan.allow_member_portal)
        self.assertFalse(library_has_feature(self.urban_lib, "member_portal"))

        from subscriptions.models import Feature
        selected = Feature.objects.filter(
            key__in=["student_portal", "member_portal", "advance_booking", "reports"]
        )
        form = PlanForm(
            data={
                "name": "Silver",
                "slug": "silver",
                "description": "Custom silver tier",
                "price": "999.00",
                "billing_cycle": Plan.BILLING_MONTHLY,
                "duration_days": 30,
                "max_books": 500,
                "max_book_copies": 1000,
                "max_members": 200,
                "plan_action": "publish",
                "confirm_publish": "on",
                "confirm_entitlement_change": "on",
                "selected_features": [str(f.pk) for f in selected],
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        plan = form.save()
        self.assertTrue(plan.allow_student_portal)
        self.assertFalse(plan.allow_teacher_portal)
        self.assertTrue(plan.allow_member_portal)
        self.assertEqual(plan.tier, "silver")

    def test_institution_only_enforced_against_rural_library(self):
        # Even on Pro plan with all flags enabled, Rural/Urban libraries never get Student/Teacher portals
        self.assertTrue(role_has_portal_access(self.inst_lib, "student"))
        self.assertTrue(role_has_portal_access(self.inst_lib, "teacher"))
        self.assertFalse(role_has_portal_access(self.inst_lib, "general"))

        self.assertFalse(role_has_portal_access(self.rural_lib, "student"))
        self.assertFalse(role_has_portal_access(self.rural_lib, "teacher"))
        self.assertTrue(role_has_portal_access(self.rural_lib, "general"))

    def test_registration_provisions_portal_user_and_emails_credentials(self):
        from django.core import mail

        student = Member.objects.create(
            owner=self.inst_admin,
            role="student",
            member_id="STU001",
            first_name="Arijit",
            last_name="Roy",
            email="arijit@example.com",
            phone="9876543210",
            date_of_birth=date(2004, 5, 1),
            gender="M",
        )
        with patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email):
            user, raw_pw, created = provision_portal_account(student, library=self.inst_lib, send_email=True)

        self.assertTrue(created)
        self.assertIsNotNone(user)
        self.assertTrue(user.check_password(raw_pw))
        student.refresh_from_db()
        self.assertEqual(student.user_id, user.pk)
        self.assertEqual(user.username, student.member_id)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(user.username, mail.outbox[0].body)
        self.assertIn("Student ID", mail.outbox[0].body)
        self.assertIn("Email OTP", mail.outbox[0].body)

    def test_auto_generated_unified_ids_match_exact_format(self):
        from django.utils import timezone
        from core.id_generator import generate_company_id, generate_role_id

        mmyy = timezone.now().strftime("%m%y")
        admin_id = generate_role_id("Dooars College Library", "admin")
        self.assertRegex(admin_id, rf"^DGDOOAD{mmyy}\d{{4}}$")

        stu = Member.objects.create(
            owner=self.inst_admin,
            role="student",
            first_name="Ayan",
            last_name="Roy",
            email="ayan.fmt@example.com",
            phone="9876543281",
            date_of_birth=date(2004, 1, 1),
            gender="M",
        )
        tch = Member.objects.create(
            owner=self.inst_admin,
            role="teacher",
            first_name="Rina",
            last_name="Sen",
            email="rina.fmt@example.com",
            phone="9876543282",
            date_of_birth=date(1985, 1, 1),
            gender="F",
        )
        mem = Member.objects.create(
            owner=self.rural_admin,
            role="general",
            first_name="Bapi",
            last_name="Das",
            email="bapi.fmt@example.com",
            phone="9876543283",
            date_of_birth=date(1992, 1, 1),
            gender="M",
        )
        self.assertRegex(stu.member_id, rf"^DGDOOST{mmyy}\d{{4}}$")
        self.assertRegex(tch.member_id, rf"^DGDOOTC{mmyy}\d{{4}}$")
        self.assertRegex(mem.member_id, rf"^DGFALMEM{mmyy}\d{{4}}$")

        s_user, _, _ = provision_portal_account(stu, library=self.inst_lib, send_email=False)
        t_user, _, _ = provision_portal_account(tch, library=self.inst_lib, send_email=False)
        m_user, _, _ = provision_portal_account(mem, library=self.rural_lib, send_email=False)
        self.assertEqual(s_user.username, stu.member_id)
        self.assertEqual(t_user.username, tch.member_id)
        self.assertEqual(m_user.username, mem.member_id)

        comp_id = generate_company_id()
        self.assertRegex(comp_id, r"^DPDG\d{6}$")

    def test_teacher_portal_login_id_equals_member_id(self):
        from django.core import mail

        teacher = Member.objects.create(
            owner=self.inst_admin,
            role="teacher",
            member_id="DGABCTC12269999",
            first_name="Debashis",
            last_name="Ghosh",
            email="debashis@example.com",
            phone="9876543299",
            date_of_birth=date(1984, 3, 15),
            gender="M",
        )
        with patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email):
            user, _, created = provision_portal_account(teacher, library=self.inst_lib, send_email=True)

        self.assertTrue(created)
        self.assertIsNotNone(user)
        self.assertEqual(user.username, "DGABCTC12269999")
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Teacher ID", mail.outbox[0].body)
        self.assertIn("DGABCTC12269999", mail.outbox[0].body)

        # Even if a teacher had an older USR... username, re-provisioning syncs it to member_id
        user.username = "USR99999999"
        user.save(update_fields=["username"])
        provision_portal_account(teacher, library=self.inst_lib, send_email=False)
        user.refresh_from_db()
        self.assertEqual(user.username, "DGABCTC12269999")

    def test_teacher_classroom_enrollment_and_study_material_access(self):
        teacher = Member.objects.create(
            owner=self.inst_admin,
            role="teacher",
            member_id="TCH001",
            first_name="Suman",
            last_name="Sen",
            email="suman@example.com",
            phone="9876543211",
            date_of_birth=date(1985, 2, 10),
            gender="M",
        )
        student_in = Member.objects.create(
            owner=self.inst_admin,
            role="student",
            member_id="STU010",
            first_name="Riya",
            last_name="Das",
            email="riya@example.com",
            phone="9876543212",
            date_of_birth=date(2005, 8, 12),
            gender="F",
        )
        student_out = Member.objects.create(
            owner=self.inst_admin,
            role="student",
            member_id="STU011",
            first_name="Kiran",
            last_name="Paul",
            email="kiran@example.com",
            phone="9876543213",
            date_of_birth=date(2005, 9, 12),
            gender="M",
        )
        t_user, t_pw, _ = provision_portal_account(teacher, library=self.inst_lib, send_email=False)
        s_in_user, s_in_pw, _ = provision_portal_account(student_in, library=self.inst_lib, send_email=False)
        s_out_user, s_out_pw, _ = provision_portal_account(student_out, library=self.inst_lib, send_email=False)

        self.client.login(username=t_user.username, password=t_pw)
        resp = self.client.post(
            reverse("portal:teacher_classroom_create"),
            {"name": "Physics 101", "subject": "Mechanics", "section": "A", "description": "Core syllabus"},
        )
        self.assertEqual(resp.status_code, 302)
        cls = Classroom.objects.get(teacher=teacher, name="Physics 101")

        # Enroll only student_in
        resp = self.client.post(
            reverse("portal:teacher_enroll_students", kwargs={"pk": cls.pk}),
            {"student_ids": [student_in.pk]},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(ClassroomEnrollment.objects.filter(classroom=cls, student=student_in).exists())

        # Upload note
        note_file = SimpleUploadedFile("lecture1.txt", b"Newton laws study notes", content_type="text/plain")
        resp = self.client.post(
            reverse("portal:teacher_upload_material", kwargs={"pk": cls.pk}),
            {
                "title": "Chapter 1 Notes",
                "material_type": StudyMaterial.TYPE_NOTE,
                "description": "Read before Monday",
                "upload_file": note_file,
            },
        )
        self.assertEqual(resp.status_code, 302)
        mat = StudyMaterial.objects.get(classroom=cls, title="Chapter 1 Notes")

        # Enrolled student receives app notification and can download material
        self.assertTrue(
            PortalNotification.objects.filter(member=student_in, notif_type=PortalNotification.TYPE_STUDY_MATERIAL).exists()
        )
        self.client.logout()
        self.client.login(username=s_in_user.username, password=s_in_pw)
        dl_resp = self.client.get(reverse("portal:student_download_material", kwargs={"pk": mat.pk}))
        self.assertEqual(dl_resp.status_code, 200)
        self.assertIn(b"Newton laws study notes", dl_resp.content)

        # Non-enrolled student cannot download material
        self.client.logout()
        self.client.login(username=s_out_user.username, password=s_out_pw)
        denied_resp = self.client.get(reverse("portal:student_download_material", kwargs={"pk": mat.pk}))
        self.assertEqual(denied_resp.status_code, 404)

    def test_rural_member_catalog_rent_status_time_period_and_prebooking_notification(self):
        from django.core import mail

        rural_member = Member.objects.create(
            owner=self.rural_admin,
            role="general",
            member_id="MEM100",
            first_name="Bikash",
            last_name="Barman",
            email="bikash@example.com",
            phone="9876543220",
            date_of_birth=date(1992, 4, 4),
            gender="M",
        )
        other_member = Member.objects.create(
            owner=self.rural_admin,
            role="general",
            member_id="MEM101",
            first_name="Tapas",
            last_name="Modak",
            email="tapas@example.com",
            phone="9876543221",
            date_of_birth=date(1990, 4, 4),
            gender="M",
        )
        m_user, m_pw, _ = provision_portal_account(rural_member, library=self.rural_lib, send_email=False)

        # Books in Rural library (1 borrowed -> on rent/unavailable, 1 available)
        book_rented = Book.objects.create(
            owner=self.rural_admin, title="Pather Panchali", author="Bibhutibhushan", isbn="ISBN-R1"
        )
        copy_rented = BookCopy.objects.create(
            book=book_rented, copy_id="DGFALBK0326001", status=BookCopy.Status.BORROWED
        )
        book_urban = Book.objects.create(
            owner=self.urban_admin, title="Feluda Samagra", author="Satyajit Ray", isbn="ISBN-U1"
        )
        BookCopy.objects.create(book=book_urban, copy_id="DGSILBK0326001", status=BookCopy.Status.AVAILABLE)

        # Active loan for rural_member with 6 days left, and rented copy held by other_member
        Transaction.objects.create(
            library=self.rural_lib,
            member=rural_member,
            book=Book.objects.create(owner=self.rural_admin, title="Gitanjali", author="Tagore", isbn="ISBN-R2"),
            issue_date=date.today() - timedelta(days=4),
            due_date=date.today() + timedelta(days=6),
            status=Transaction.STATUS_ISSUED,
        )
        Transaction.objects.create(
            library=self.rural_lib,
            member=other_member,
            book=book_rented,
            book_copy=copy_rented,
            issue_date=date.today() - timedelta(days=3),
            due_date=date.today() + timedelta(days=5),
            status=Transaction.STATUS_ISSUED,
        )

        self.client.login(username=m_user.username, password=m_pw)

        # Can check own library's on-rent books and cross-library directory
        books_resp = self.client.get(reverse("portal:member_books") + "?availability=rented")
        self.assertEqual(books_resp.status_code, 200)
        self.assertContains(books_resp, "Pather Panchali")
        self.assertContains(books_resp, "On Rent")

        catalog_resp = self.client.get(reverse("portal:member_library_catalog") + "?q=Feluda")
        self.assertEqual(catalog_resp.status_code, 200)
        self.assertContains(catalog_resp, "Siliguri Town Library")

        loans_resp = self.client.get(reverse("portal:member_loans"))
        self.assertEqual(loans_resp.status_code, 200)
        self.assertContains(loans_resp, "6 days left")

        # Place pre-booking for the rented book
        pb_resp = self.client.post(reverse("portal:member_prebook_book", kwargs={"book_id": book_rented.pk}))
        self.assertEqual(pb_resp.status_code, 302)
        pb = BookPreBooking.objects.get(member=rural_member, book=book_rented)
        self.assertEqual(pb.status, BookPreBooking.STATUS_PENDING)

        # Simulate book return -> copy becomes AVAILABLE -> notify_next_prebooking_for_book runs
        copy_rented.status = BookCopy.Status.AVAILABLE
        copy_rented.save(update_fields=["status"])
        def _sync_tracked(subject, plain_message, html_message, recipient, **kwargs):
            return _sync_send_basic_email(subject, plain_message, html_message, recipient)

        with patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email), \
             patch("core.email_service.send_tracked_email", side_effect=_sync_tracked):
            notified = notify_next_prebooking_for_book(self.rural_lib, book_rented)

        self.assertIsNotNone(notified)
        pb.refresh_from_db()
        self.assertEqual(pb.status, BookPreBooking.STATUS_READY)
        self.assertTrue(
            PortalNotification.objects.filter(
                member=rural_member,
                notif_type=PortalNotification.TYPE_PREBOOKING_READY,
                related_book=book_rented,
            ).exists()
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Pather Panchali", mail.outbox[0].subject)

    def test_member_qr_pickup_requires_librarian_approval_and_issues_once(self):
        from portal.qr_issue import approve_mobile_pickup, start_mobile_pickup

        student = Member.objects.create(
            owner=self.inst_admin, role="student", member_id="QRSTU01",
            first_name="Mita", last_name="Roy", email="mita.qr@example.com",
            phone="9876500011", date_of_birth=date(2006, 1, 1), gender="F",
        )
        book = Book.objects.create(owner=self.inst_admin, title="QR Checkout Book", author="Author", isbn="QR-001")
        copy = BookCopy.objects.create(book=book, copy_id="DGQR1BK1226001", status=BookCopy.Status.AVAILABLE)
        booking = BookPreBooking.objects.create(
            library=self.inst_lib, member=student, book=book, book_copy=copy,
            status=BookPreBooking.STATUS_READY, expires_at=date.today() + timedelta(days=2),
        )
        order, error = start_mobile_pickup(self.inst_lib, student, copy.copy_id)
        self.assertIsNone(error)
        self.assertEqual(order["booking"].pk, booking.pk)
        desk = QRIssueDesk.objects.get(library=self.inst_lib)
        self.assertEqual(desk.pending_booking_id, booking.pk)
        self.assertFalse(desk.challenge_token)
        result, error = approve_mobile_pickup(self.inst_lib, booking.pk, self.inst_admin)
        self.assertIsNone(error)
        self.assertEqual(result["transaction"].book_copy_id, copy.pk)
        self.assertEqual(result["transaction"].member_id, student.pk)
        self.assertEqual(result["booking"].status, BookPreBooking.STATUS_FULFILLED)
        self.assertEqual(BookCopy.objects.get(pk=copy.pk).status, BookCopy.Status.BORROWED)
        desk.refresh_from_db()
        self.assertIsNotNone(desk.consumed_at)
        second_result, second_error = approve_mobile_pickup(self.inst_lib, booking.pk, self.inst_admin)
        self.assertIsNone(second_result)
        self.assertIn("no pickup", second_error.lower())

    def test_qr_pickup_rescan_refreshes_version_for_reopened_popup(self):
        import time
        from pathlib import Path
        from django.conf import settings

        student = Member.objects.create(
            owner=self.inst_admin, role="student", member_id="QRSTU09",
            first_name="Koyel", last_name="Sen", email="koyel.qr@example.com",
            phone="9876500099", date_of_birth=date(2006, 2, 1), gender="F",
        )
        st_user, _, _ = provision_portal_account(student, library=self.inst_lib, send_email=False)
        book = Book.objects.create(owner=self.inst_admin, title="Reopen Popup Book", author="Author", isbn="QR-009")
        copy = BookCopy.objects.create(book=book, copy_id="DGQR9BK1226001", status=BookCopy.Status.AVAILABLE)
        BookPreBooking.objects.create(
            library=self.inst_lib, member=student, book=book, book_copy=copy,
            status=BookPreBooking.STATUS_READY, expires_at=date.today() + timedelta(days=2),
        )

        # 1. Student scans reserved copy QR
        self.client.force_login(st_user)
        scan_url = reverse("portal:student_scan_issue_qr")
        first_scan = self.client.post(
            scan_url,
            data=f'{{"copy_id": "{copy.copy_id}"}}',
            content_type="application/json",
        )
        self.assertEqual(first_scan.status_code, 200)

        # 2. Admin sees pending pickup version V1
        self.client.force_login(self.inst_admin)
        pending_url = reverse("portal:pickup_approval_pending")
        v1_data = self.client.get(pending_url).json()
        v1 = v1_data["version"]
        booking_id = v1_data["booking_id"]

        # 3. Librarian clicks X (dismiss) without approving/rejecting; desk frees up cleanly
        dismiss_resp = self.client.post(
            reverse("portal:pickup_dismiss"),
            {"booking_id": str(booking_id)},
        )
        self.assertEqual(dismiss_resp.status_code, 200)
        self.assertFalse(self.client.get(pending_url).json()["pending"])

        # 4. Clicking notification link (?booking_id=...) still re-arms popup, OR member re-scan works immediately
        time.sleep(0.02)
        self.client.force_login(st_user)
        rescan = self.client.post(
            scan_url,
            data=f'{{"copy_id": "{copy.copy_id}"}}',
            content_type="application/json",
        )
        self.assertEqual(rescan.status_code, 200)

        # 5. Another pre-booked member is NOT blocked after dismiss either, and re-scan emits a new version V2
        self.client.force_login(self.inst_admin)
        v2 = self.client.get(pending_url).json()["version"]
        self.assertNotEqual(v1, v2)

        # Also verify another student scanning a different book after dismiss succeeds immediately
        student2 = Member.objects.create(
            owner=self.inst_admin, role="student", member_id="QRSTU10",
            first_name="Nila", last_name="Das", email="nila.qr@example.com",
            phone="9876500100", date_of_birth=date(2006, 3, 1), gender="F",
        )
        st_user2, _, _ = provision_portal_account(student2, library=self.inst_lib, send_email=False)
        book2 = Book.objects.create(owner=self.inst_admin, title="Second QR Book", author="Author 2", isbn="QR-010")
        copy2 = BookCopy.objects.create(book=book2, copy_id="DGQR10BK1226001", status=BookCopy.Status.AVAILABLE)
        BookPreBooking.objects.create(
            library=self.inst_lib, member=student2, book=book2, book_copy=copy2,
            status=BookPreBooking.STATUS_READY, expires_at=date.today() + timedelta(days=2),
        )
        self.client.force_login(self.inst_admin)
        self.assertEqual(self.client.post(reverse("portal:pickup_dismiss"), {"booking_id": str(booking_id)}).status_code, 200)
        self.client.force_login(st_user2)
        scan2 = self.client.post(scan_url, data=f'{{"copy_id": "{copy2.copy_id}"}}', content_type="application/json")
        self.assertEqual(scan2.status_code, 200)

        notif_js = (Path(settings.BASE_DIR) / "static/js/notifications.js").read_text(encoding="utf-8")
        self.assertIn("dg-pickup-dismissed-v:", notif_js)
        self.assertIn("notifyPickupDismissed", notif_js)
        self.assertNotIn("dg-pickup-popup-dismissed-", notif_js)

    def test_prebooking_active_unique_constraint_rejects_duplicate(self):
        from django.db import IntegrityError, transaction

        student = Member.objects.create(
            owner=self.inst_admin, role="student", member_id="QRSTU02",
            first_name="Arun", last_name="Das", email="arun.qr@example.com",
            phone="9876500012", date_of_birth=date(2006, 1, 2), gender="M",
        )
        book = Book.objects.create(owner=self.inst_admin, title="Unique Hold Book", author="Author", isbn="QR-002")
        BookPreBooking.objects.create(library=self.inst_lib, member=student, book=book, status=BookPreBooking.STATUS_PENDING)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BookPreBooking.objects.create(library=self.inst_lib, member=student, book=book, status=BookPreBooking.STATUS_READY)

    def test_public_library_manual_book_id_use_code_triggers_same_approval_popup(self):
        from decimal import Decimal
        from subscriptions.models import Feature, Plan, PlanEntitlement, Subscription

        pub_admin = User.objects.create_user(username="pub_qr_adm", email="pubqr@example.com", password="!")
        pub_lib = Library.objects.create(
            user=pub_admin, library_name="Public QR Library", institute_name="Public QR",
            institute_type="government_urban", institute_email="pubqr@example.com",
            address="Station Rd", district="Alipurduar", state="WB", country="India",
        )
        plan = Plan.objects.create(
            name="Urban QR Plan", slug="urban-pro-qr-test", tier=Plan.TIER_PRO, price=Decimal("499.00"),
            billing_cycle="monthly", duration_days=30, is_active=True, is_draft=False,
            feature_catalog_managed=True,
        )
        for key in (
            "library_dashboard", "book_list", "book_issue", "member_portal", "member_dashboard",
            "member_book_catalog", "member_borrowing_history", "member_book_requests",
            "advance_booking", "member_prebooking", "in_app_notifications",
        ):
            feat = Feature.objects.filter(key=key).first()
            if feat:
                PlanEntitlement.objects.update_or_create(plan=plan, feature=feat, defaults={"is_enabled": True})
        Subscription.objects.create(
            library=pub_lib, plan=plan, status=Subscription.STATUS_ACTIVE,
            start_date=date.today(), expiry_date=date.today() + timedelta(days=30),
        )

        member = Member.objects.create(
            owner=pub_admin, role="general", member_id="DGPUBMEM01",
            first_name="Ratan", last_name="Sen", email="ratan@example.com",
            phone="9876511122", date_of_birth=date(1994, 5, 1), gender="M",
        )
        m_user, _, _ = provision_portal_account(member, library=pub_lib, send_email=False)
        book = Book.objects.create(owner=pub_admin, title="Feluda Complete", author="Satyajit Ray", isbn="9788177560000")
        copy = BookCopy.objects.create(book=book, copy_id="DGPUBBK1226001", status=BookCopy.Status.AVAILABLE)
        pb = BookPreBooking.objects.create(
            library=pub_lib, member=member, book=book, book_copy=copy,
            status=BookPreBooking.STATUS_READY, expires_at=date.today() + timedelta(days=2),
        )

        self.client.force_login(m_user)
        prebook_html = self.client.get(reverse("portal:member_prebookings")).content.decode("utf-8")
        self.assertIn("Copy Book ID", prebook_html)
        self.assertIn(copy.copy_id, prebook_html)

        # Member pastes "Book ID: <copy_id>" and clicks Use Code -> succeeds cleanly
        scan_resp = self.client.post(
            reverse("portal:student_scan_issue_qr"),
            data=f'{{"scan_value": "Book ID: {copy.copy_id}", "booking_id": {pb.pk}}}',
            content_type="application/json",
        )
        self.assertEqual(scan_resp.status_code, 200)
        self.assertTrue(scan_resp.json()["success"])

        # Public library admin receives the SAME pickup approval popup (never blocked by student_book_requests)
        self.client.force_login(pub_admin)
        pending_resp = self.client.get(reverse("portal:pickup_approval_pending"))
        self.assertEqual(pending_resp.status_code, 200)
        pending_data = pending_resp.json()
        self.assertTrue(pending_data["pending"])
        self.assertEqual(pending_data["copy_id"], copy.copy_id)
        self.assertEqual(pending_data["booking_id"], pb.pk)

        decide_resp = self.client.post(
            reverse("portal:pickup_decide"),
            {"booking_id": str(pb.pk), "decision": "approve"},
        )
        self.assertEqual(decide_resp.status_code, 302)
        copy.refresh_from_db()
        pb.refresh_from_db()
        self.assertEqual(copy.status, BookCopy.Status.BORROWED)
        self.assertEqual(pb.status, BookPreBooking.STATUS_FULFILLED)


@override_settings(SECURE_SSL_REDIRECT=False)
class Module2PortalClearanceReviewsRequestsTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username="m2_admin", password="secret")
        self.lib = Library.objects.create(
            user=self.admin,
            library_name="M2 Library",
            institute_name="M2 Institute",
            institute_type="Institution",
            institute_email="m2@example.com",
            address="Main Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.lib.rules.is_setup_complete = True
        self.lib.rules.save()
        self.teacher = Member.objects.create(
            owner=self.admin,
            role="teacher",
            member_id="DGM2TC12260001",
            first_name="Kalyan",
            last_name="Sen",
            email="kalyan@example.com",
            phone="9876543299",
            date_of_birth=date(1970, 5, 5),
            gender="M",
        )
        self.t_user, self.t_pw, _ = provision_portal_account(self.teacher, library=self.lib, send_email=False)
        self.book = Book.objects.create(
            owner=self.admin, title="Signals & Systems", author="Oppenheim", isbn="9780138147570"
        )
        BookCopy.objects.create(book=self.book, copy_id="DGM2LBK0326001", status=BookCopy.Status.AVAILABLE)

    def test_self_service_clearance_request_and_qr_verification(self):
        from portal.models import ClearanceRequest
        from members.clearance_certificate import compute_clearance_signature

        self.client.login(username=self.t_user.username, password=self.t_pw)
        req_resp = self.client.post(
            reverse("portal:clearance_request"),
            {"reason": "retirement", "notes": "Retiring next month"},
        )
        self.assertRedirects(req_resp, reverse("portal:clearance_request"))
        cr = ClearanceRequest.objects.get(member=self.teacher)
        self.assertEqual(cr.reason, "retirement")
        self.assertEqual(cr.status, ClearanceRequest.STATUS_PENDING)

        # Admin sees request on pending_clearance and approves clearance_only
        self.client.force_login(self.admin)
        pend_resp = self.client.get(reverse("members:pending_clearance"))
        self.assertContains(pend_resp, "Kalyan Sen")

        clr_resp = self.client.post(
            reverse("members:issue_clearance", args=[self.teacher.pk]),
            data='{"confirm": true, "target_status": "cleared_only"}',
            content_type="application/json",
        )
        self.assertEqual(clr_resp.status_code, 200)
        cr.refresh_from_db()
        self.teacher.refresh_from_db()
        self.assertEqual(cr.status, ClearanceRequest.STATUS_APPROVED)
        self.assertEqual(self.teacher.clearance_status, "cleared")

        # Portal member downloads PDF certificate
        self.client.login(username=self.t_user.username, password=self.t_pw)
        pdf_resp = self.client.get(reverse("portal:clearance_certificate"))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp["Content-Type"], "application/pdf")
        self.assertTrue(pdf_resp.content.startswith(b"%PDF"))

        # Public QR verification valid & invalid checks
        self.client.logout()
        sig = compute_clearance_signature(self.teacher)
        ok_verify = self.client.get(reverse("members:verify_clearance", args=[self.teacher.pk, sig]))
        self.assertEqual(ok_verify.status_code, 200)
        self.assertContains(ok_verify, "VERIFIED AUTHENTIC CERTIFICATE")

        bad_verify = self.client.get(reverse("members:verify_clearance", args=[self.teacher.pk, "tampered00000000"]))
        self.assertEqual(bad_verify.status_code, 200)
        self.assertContains(bad_verify, "INVALID OR UNCLEARED CERTIFICATE")

    def test_portal_book_reviews_and_acquisition_requests(self):
        from portal.models import BookAcquisitionRequest, BookReview

        self.client.login(username=self.t_user.username, password=self.t_pw)
        rev_resp = self.client.post(
            reverse("portal:book_reviews", args=[self.book.pk]),
            {"rating": 5, "review_text": "Classic reference text."},
        )
        self.assertRedirects(rev_resp, reverse("portal:book_reviews", args=[self.book.pk]))
        self.assertTrue(BookReview.objects.filter(book=self.book, member=self.teacher, rating=5).exists())

        books_resp = self.client.get(reverse("portal:teacher_books"))
        self.assertContains(books_resp, "5.0 (1)")

        # Submit new book purchase request
        req_resp = self.client.post(
            reverse("portal:book_requests"),
            {"title": "Clean Architecture", "author": "Robert C. Martin", "reason": "Course reference"},
        )
        self.assertRedirects(req_resp, reverse("portal:book_requests"))
        acq = BookAcquisitionRequest.objects.get(member=self.teacher, title="Clean Architecture")

        # Adding the matching book to catalogue automatically marks Ordered & sends PortalNotification
        Book.objects.create(
            owner=self.admin,
            title="Clean Architecture",
            author="Robert C. Martin",
            isbn="9780134494166",
            total_copies=3,
            available_copies=3,
        )
        acq.refresh_from_db()
        self.assertEqual(acq.status, BookAcquisitionRequest.STATUS_ORDERED)
        self.assertTrue(
            PortalNotification.objects.filter(member=self.teacher, title__icontains="Clean Architecture").exists()
        )

        # Admin can reject an unfulfilled request from books:acquisition_requests
        self.client.force_login(self.admin)
        rej_req = BookAcquisitionRequest.objects.create(
            library=self.lib,
            member=self.teacher,
            title="Out of Scope Book",
            author="Unknown Author",
            reason="Optional read",
        )
        adm_resp = self.client.post(
            reverse("books:acquisition_requests"),
            {"request_id": rej_req.pk, "action": "reject"},
        )
        self.assertRedirects(adm_resp, reverse("books:acquisition_requests"))
        rej_req.refresh_from_db()
        self.assertEqual(rej_req.status, BookAcquisitionRequest.STATUS_REJECTED)

        # Teacher classroom detail page renders modern file dropzone cleanly
        from portal.models import Classroom
        cls = Classroom.objects.create(
            library=self.lib,
            teacher=self.teacher,
            name="Algorithms Lab",
            subject="Computer Science",
            section="A",
        )
        self.client.login(username=self.t_user.username, password=self.t_pw)
        cls_resp = self.client.get(reverse("portal:teacher_classroom_detail", args=[cls.pk]) + "?tab=materials")
        self.assertEqual(cls_resp.status_code, 200)
        cls_html = cls_resp.content.decode("utf-8")
        self.assertIn("tcd-dropzone", cls_html)
        self.assertIn("tcdFilePreview", cls_html)

    def test_shared_portal_routes_block_when_subscription_lacks_portal_access(self):
        from subscriptions.models import Plan, Subscription

        plan = Plan.objects.create(
            name="Basic",
            slug="basic-m2-lock",
            tier=Plan.TIER_BASIC,
            price=0,
            is_active=True,
            is_draft=False,
            duration_days=30,
            allow_teacher_portal=False,
            allow_student_portal=False,
        )
        Subscription.objects.create(
            library=self.lib,
            plan=plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )

        self.client.login(username=self.t_user.username, password=self.t_pw)
        for url_name in ("portal:id_card", "portal:clearance_request", "portal:book_requests", "portal:my_fines"):
            resp = self.client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 403, msg=f"{url_name} should return 403 when plan disables portal")


def _sync_send_email_with_attachments(subject, plain_message, html_message, recipient, attachments=None):
    email_service._send_email_task(subject, plain_message, html_message, recipient, attachments=attachments)
    return True


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    SECURE_SSL_REDIRECT=False,
)
class NonAcademicSelfRegistrationAndQRCardTests(TestCase):
    def setUp(self):
        from decimal import Decimal
        from accounts.models import MemberSettings

        self.inst_admin = User.objects.create_user(username="inst_sr_adm", password=None)
        self.inst_lib = Library.objects.create(
            user=self.inst_admin, library_name="College Inst", institute_name="College",
            institute_type="college_library", institute_email="inst.sr@example.com",
            address="Rd 1", district="Alipurduar", state="WB", country="India",
        )
        inst_cfg, _ = MemberSettings.objects.get_or_create(library=self.inst_lib)
        inst_cfg.allow_self_registration = True
        inst_cfg.save()

        self.pub_admin = User.objects.create_user(username="pub_sr_adm", password=None)
        self.pub_lib = Library.objects.create(
            user=self.pub_admin, library_name="Falakata Public Library", institute_name="Falakata",
            institute_type="public_library", institute_email="pub.sr@example.com",
            address="Station Rd", district="Alipurduar", state="WB", country="India",
        )
        self.pub_cfg, _ = MemberSettings.objects.get_or_create(library=self.pub_lib)
        self.pub_cfg.allow_self_registration = True
        self.pub_cfg.require_admin_approval = True
        self.pub_cfg.membership_fee = Decimal("150.00")
        self.pub_cfg.membership_validity_days = 180
        self.pub_cfg.save()

    @patch("core.email_service.send_email_with_attachments", side_effect=_sync_send_email_with_attachments)
    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_self_register_payment_approval_qr_card_and_validity(self, _mock_mail, _mock_att):
        import re
        from django.core import mail
        from django.core.cache import cache
        from members.id_card import compute_member_card_signature
        from members.models import MemberRegistrationRequest

        cache.clear()

        # 1. Directory lists non-academic library ONLY (academic excluded)
        dir_html = self.client.get(reverse("portal:member_self_register")).content.decode("utf-8")
        self.assertIn("Falakata Public Library", dir_html)
        self.assertNotIn("College Inst", dir_html)

        # Direct access to academic library self-register is blocked
        acad_resp = self.client.get(
            reverse("portal:member_self_register_library", args=[self.inst_lib.library_code])
        )
        self.assertRedirects(acad_resp, reverse("portal:member_self_register"))

        # 2. Applicant submits self-registration & verifies Email OTP
        reg_url = reverse("portal:member_self_register_library", args=[self.pub_lib.library_code])
        r1 = self.client.post(reg_url, {
            "action": "send_otp",
            "first_name": "Souvik",
            "last_name": "Roy",
            "email": "souvik.self@example.com",
            "phone": "9876543219",
            "date_of_birth": "1996-05-14",
            "gender": "M",
            "address": "Falakata Ward 4",
            "occupation": "Writer",
            "area_type": "urban",
        })
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        otp_match = re.search(r"\b(\d{6})\b", mail.outbox[-1].body)
        self.assertIsNotNone(otp_match)

        r2 = self.client.post(reg_url, {
            "action": "verify_otp",
            "otp_code": otp_match.group(1),
        })
        req = MemberRegistrationRequest.objects.get(library=self.pub_lib, email="souvik.self@example.com")
        self.assertEqual(req.status, MemberRegistrationRequest.STATUS_PENDING_PAYMENT)
        self.assertEqual(req.payment_status, MemberRegistrationRequest.PAY_PENDING)
        self.assertRedirects(
            r2,
            f"{reverse('portal:member_self_register_payment', args=[req.request_code])}?token={req.access_token}",
            fetch_redirect_response=False,
        )

        # 3. Applicant submits payment -> status becomes pending_approval
        pay_url = f"{reverse('portal:member_self_register_payment', args=[req.request_code])}?token={req.access_token}"
        r3 = self.client.post(pay_url, {
            "action": "submit_reference",
            "token": req.access_token,
            "payment_method": "cash",
            "payment_reference": "UTR99887766",
        })
        req.refresh_from_db()
        self.assertEqual(req.status, MemberRegistrationRequest.STATUS_PENDING_APPROVAL)
        self.assertEqual(req.payment_status, MemberRegistrationRequest.PAY_SUBMITTED)
        self.assertRedirects(
            r3,
            f"{reverse('portal:member_self_register_status', args=[req.request_code])}?token={req.access_token}",
            fetch_redirect_response=False,
        )

        # 4. Admin views queue and approves -> permanent Member + validity + PDF QR card emailed
        self.client.force_login(self.pub_admin)
        queue_html = self.client.get(reverse("members:member_registrations")).content.decode("utf-8")
        self.assertIn(req.request_code, queue_html)
        self.assertIn("UTR99887766", queue_html)

        mail_before = len(mail.outbox)
        app_resp = self.client.post(reverse("members:member_registration_approve", args=[req.pk]))
        req.refresh_from_db()
        self.assertEqual(req.status, MemberRegistrationRequest.STATUS_APPROVED)
        member = req.member
        self.assertIsNotNone(member)
        self.assertRedirects(app_resp, reverse("members:member_detail", args=[member.pk]), fetch_redirect_response=False)
        self.assertEqual(member.status, "active")
        self.assertEqual(member.role, "general")
        self.assertEqual(member.membership_valid_from, date.today())
        self.assertEqual(member.membership_expires_at, date.today() + timedelta(days=180))
        self.assertIsNotNone(member.user)

        # Two independent emails: Login Confirmation + A5 Membership Card.
        from io import BytesIO
        from pypdf import PdfReader
        from members.models import Member

        self.assertEqual(len(mail.outbox), mail_before + 2)

        login_mail = mail.outbox[-2]
        card_mail = mail.outbox[-1]

        # 1. Login confirmation email
        self.assertEqual(login_mail.to, ["souvik.self@example.com"])
        self.assertIn(member.member_id, login_mail.body)
        self.assertIn("Member ID", login_mail.body)
        self.assertIn("Email OTP", login_mail.body)
        self.assertEqual(len(login_mail.attachments), 0)

        # 2. Digital Library Membership Card PNG email
        from PIL import Image as PILImage
        self.assertEqual(card_mail.to, ["souvik.self@example.com"])
        self.assertEqual(len(card_mail.attachments), 1)

        att_name, att_bytes, att_mime = card_mail.attachments[0]
        self.assertTrue(att_name.startswith("membership_card_Digital_"))
        self.assertTrue(att_name.endswith(".png"))
        self.assertEqual(att_mime, "image/png")
        self.assertTrue(att_bytes.startswith(b"\x89PNG"))
        with PILImage.open(BytesIO(att_bytes)) as card_im:
            self.assertEqual(card_im.size, (1400, 920))

        # Independent email delivery status must be persisted.
        req.refresh_from_db()
        self.assertTrue(req.credentials_email_sent)
        self.assertTrue(req.membership_card_email_sent)
        self.assertIsNotNone(req.credentials_email_sent_at)
        self.assertIsNotNone(req.membership_card_email_sent_at)
        self.assertEqual(req.credentials_email_error, "")
        self.assertEqual(req.membership_card_email_error, "")

        # 3. Retrying already successful emails must not send duplicates.
        mail_after_approval = len(mail.outbox)
        member_count_before_retry = Member.objects.filter(
            owner=self.pub_admin,
            email="souvik.self@example.com",
        ).count()

        retry_login = self.client.post(
            reverse("members:member_registration_approve", args=[req.pk]),
            {"delivery": "credentials"},
        )
        self.assertEqual(retry_login.status_code, 302)
        self.assertEqual(len(mail.outbox), mail_after_approval)

        retry_card = self.client.post(
            reverse("members:member_registration_approve", args=[req.pk]),
            {"delivery": "card"},
        )
        self.assertEqual(retry_card.status_code, 302)
        self.assertEqual(len(mail.outbox), mail_after_approval)

        self.assertEqual(
            Member.objects.filter(
                owner=self.pub_admin,
                email="souvik.self@example.com",
            ).count(),
            member_count_before_retry,
        )
        self.assertEqual(member_count_before_retry, 1)

        # 5. Public QR Verification works for both admin and member, rejects tampered sig
        sig = compute_member_card_signature(member)
        verify_url = reverse("members:verify_card", args=[member.pk, sig])
        self.client.logout()
        v_resp = self.client.get(verify_url)
        self.assertEqual(v_resp.status_code, 200)
        v_html = v_resp.content.decode("utf-8")
        self.assertIn("VERIFIED ACTIVE MEMBERSHIP", v_html)
        self.assertIn("Souvik Roy", v_html)
        self.assertIn(member.member_id, v_html)
        self.assertIn("Falakata Public Library", v_html)

        bad_resp = self.client.get(reverse("members:verify_card", args=[member.pk, "badsignature000"]))
        self.assertEqual(bad_resp.status_code, 200)
        self.assertIn("INVALID DIGITAL CARD QR", bad_resp.content.decode("utf-8"))
        self.assertNotIn("Souvik Roy", bad_resp.content.decode("utf-8"))

        # 6. Member logs into portal, sees validity & QR card link, and downloads PDF card
        self.client.force_login(member.user)
        dash_html = self.client.get(reverse("portal:member_dashboard")).content.decode("utf-8")
        self.assertIn("Digital Membership Card", dash_html)
        self.assertIn(member.member_id, dash_html)
        self.assertEqual(self.client.get(reverse("portal:id_card")).status_code, 200)

        # 7. When validity expires, verify_card shows expired & admin can renew
        member.membership_expires_at = date.today() - timedelta(days=1)
        member.save(update_fields=["membership_expires_at"])
        self.assertTrue(member.is_membership_expired)
        exp_html = self.client.get(verify_url).content.decode("utf-8")
        self.assertIn("MEMBERSHIP EXPIRED", exp_html)

        # General members must use the renewal request workflow.
        # The legacy manual validity endpoint must not renew their membership.
        expired_on = member.membership_expires_at
        self.client.force_login(self.pub_admin)
        response = self.client.post(
            reverse("members:member_renew_validity", args=[member.pk])
        )
        self.assertEqual(response.status_code, 302)

        member.refresh_from_db()
        self.assertEqual(member.membership_expires_at, expired_on)
        self.assertTrue(member.is_membership_expired)

    def test_renewal_requires_verified_payment_and_preserves_existing_account(self):
        portal_user = User.objects.create_user(
            username="renewal_existing_member",
            password="test-password",
            is_active=True,
        )

        member = Member.objects.create(
            owner=self.pub_admin,
            user=portal_user,
            role="general",
            status="membership_closed",
            first_name="Souvik",
            last_name="Renewal",
            email="souvik.renewal@example.com",
            phone="9876543210",
            date_of_birth=date(2000, 1, 1),
            gender="M",
            membership_expires_at=timezone.localdate() - timedelta(days=1),
        )

        original_member_pk = member.pk
        original_member_id = member.member_id
        original_user_pk = portal_user.pk
        today = timezone.localdate()

        renewal = MemberRenewalRequest.objects.create(
            library=self.pub_lib,
            member=member,
            fee_amount=Decimal("300.00"),
            monthly_fee_rate=Decimal("150.00"),
            billing_months=2,
            payment_status=MemberRenewalRequest.PAY_SUBMITTED,
            status=MemberRenewalRequest.STATUS_PENDING_APPROVAL,
        )

        with self.assertRaisesRegex(ValueError, "Payment must be separately verified"):
            approve_membership_renewal(
                renewal,
                approved_by=self.pub_admin,
            )

        member.refresh_from_db()
        renewal.refresh_from_db()
        self.assertEqual(member.status, "membership_closed")
        self.assertEqual(renewal.status, MemberRenewalRequest.STATUS_PENDING_APPROVAL)

        renewal.payment_status = MemberRenewalRequest.PAY_PAID
        renewal.save(update_fields=["payment_status"])

        renewed_member = approve_membership_renewal(
            renewal,
            approved_by=self.pub_admin,
        )

        member.refresh_from_db()
        portal_user.refresh_from_db()
        renewal.refresh_from_db()

        self.assertEqual(renewed_member.pk, original_member_pk)
        self.assertEqual(member.member_id, original_member_id)
        self.assertEqual(member.user_id, original_user_pk)
        self.assertEqual(portal_user.pk, original_user_pk)
        self.assertEqual(member.status, "active")
        self.assertTrue(portal_user.is_active)
        self.assertEqual(member.membership_valid_from, today)
        self.assertEqual(
            member.membership_expires_at,
            add_calendar_months(today, 2),
        )
        self.assertEqual(renewal.status, MemberRenewalRequest.STATUS_APPROVED)
        self.assertEqual(renewal.reviewed_by, self.pub_admin)

    def test_portal_member_photo_renders_in_topbar_button_and_serves_image(self):
        tiny_png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
            b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        member = Member.objects.create(
            owner=self.pub_admin,
            role="general",
            first_name="Suman",
            last_name="Roy",
            email="suman.photo@example.com",
            phone="9876543299",
            date_of_birth=date(1996, 3, 15),
            gender="M",
            status="active",
            photo=tiny_png,
            photo_mime_type="image/png",
        )
        portal_user, pw, _ = provision_portal_account(member, library=self.pub_lib, send_email=False)
        self.assertTrue(self.client.login(username=portal_user.username, password=pw))

        photo_url = reverse("portal:member_photo")
        photo_resp = self.client.get(photo_url)
        self.assertEqual(photo_resp.status_code, 200)
        self.assertEqual(photo_resp["Content-Type"], "image/png")
        self.assertEqual(photo_resp.content, tiny_png)

        dash_resp = self.client.get(reverse("portal:member_dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, photo_url)
        self.assertContains(dash_resp, "dg-profile-menu__avatar-img")

        # Without photo -> 404 from endpoint and initials fallback in topbar
        member.photo = None
        member.save(update_fields=["photo"])
        self.assertEqual(self.client.get(photo_url).status_code, 404)
        dash_no_photo = self.client.get(reverse("portal:member_dashboard"))
        self.assertEqual(dash_no_photo.status_code, 200)
        self.assertNotContains(dash_no_photo, 'class="dg-profile-menu__avatar-img"')

        # Turning off enable_member_id_download blocks portal download (403) while keeping inline View (200)
        cfg = self.pub_lib.member_settings
        cfg.enable_member_id_download = False
        cfg.save(update_fields=["enable_member_id_download"])
        self.assertEqual(self.client.get(reverse("portal:id_card_download")).status_code, 403)
        self.assertEqual(self.client.get(reverse("portal:id_card_download") + "?disposition=inline").status_code, 200)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    SECURE_SSL_REDIRECT=False,
)
class AutoFulfillBookAcquisitionRequestTests(TestCase):
    def setUp(self):
        self.admin_a = User.objects.create_user(username="acq_adm_a", password=None)
        self.lib_a = Library.objects.create(
            user=self.admin_a,
            library_name="North College Library",
            institute_name="North College",
            institute_type="college_library",
            institute_email="acq.a@example.com",
            address="Main St",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.lib_a.rules.is_setup_complete = True
        self.lib_a.rules.save()

        self.admin_b = User.objects.create_user(username="acq_adm_b", password=None)
        self.lib_b = Library.objects.create(
            user=self.admin_b,
            library_name="South College Library",
            institute_name="South College",
            institute_type="college_library",
            institute_email="acq.b@example.com",
            address="South St",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.lib_b.rules.is_setup_complete = True
        self.lib_b.rules.save()

        self.student = Member.objects.create(
            owner=self.admin_a,
            role="student",
            member_id="ACQ-STU-01",
            first_name="Neha",
            last_name="Das",
            email="neha.acq@example.com",
            phone="9876543211",
            date_of_birth=date(2004, 2, 10),
            gender="F",
            status="active",
        )
        self.teacher = Member.objects.create(
            owner=self.admin_a,
            role="teacher",
            member_id="ACQ-TCH-01",
            first_name="Arjun",
            last_name="Sen",
            email="arjun.acq@example.com",
            phone="9876543212",
            date_of_birth=date(1985, 7, 12),
            gender="M",
            status="active",
        )
        self.cancelled_member = Member.objects.create(
            owner=self.admin_a,
            role="student",
            member_id="ACQ-STU-02",
            first_name="Rohan",
            last_name="Roy",
            email="rohan.acq@example.com",
            phone="9876543213",
            date_of_birth=date(2004, 4, 15),
            gender="M",
            status="active",
        )

    def test_requested_book_auto_updates_and_notifies_when_added_to_library(self):
        from django.core import mail
        from core.email_service import _deliver_email_delivery
        from core.models import EmailDelivery
        from portal.models import BookAcquisitionRequest

        req_student = BookAcquisitionRequest.objects.create(
            library=self.lib_a,
            member=self.student,
            title="Designing Data-Intensive Applications",
            author="Martin Kleppmann",
            reason="Systems course reference",
            status=BookAcquisitionRequest.STATUS_PENDING,
        )
        req_teacher = BookAcquisitionRequest.objects.create(
            library=self.lib_a,
            member=self.teacher,
            title="Designing Data-Intensive Applications",
            author="Kleppmann",
            reason="Faculty lecture prep",
            status=BookAcquisitionRequest.STATUS_APPROVED,
        )
        req_cancelled = BookAcquisitionRequest.objects.create(
            library=self.lib_a,
            member=self.cancelled_member,
            title="Designing Data-Intensive Applications",
            author="Martin Kleppmann",
            reason="No longer needed",
            status=BookAcquisitionRequest.STATUS_CANCELLED,
        )

        # 1. Adding the exact book in a DIFFERENT library must NEVER notify or fulfill lib_a requests
        mail.outbox.clear()
        Book.objects.create(
            owner=self.admin_b,
            title="Designing Data-Intensive Applications",
            author="Martin Kleppmann",
            isbn="9781449373320",
            total_copies=2,
            available_copies=2,
        )
        req_student.refresh_from_db()
        req_teacher.refresh_from_db()
        self.assertEqual(req_student.status, BookAcquisitionRequest.STATUS_PENDING)
        self.assertEqual(req_teacher.status, BookAcquisitionRequest.STATUS_APPROVED)
        self.assertEqual(PortalNotification.objects.filter(library=self.lib_a).count(), 0)
        self.assertEqual(len(mail.outbox), 0)

        # 2. Adding a book with the same title but a DIFFERENT author in lib_a must NOT match
        Book.objects.create(
            owner=self.admin_a,
            title="Designing Data-Intensive Applications",
            author="Someone Else",
            isbn="9780000000001",
            total_copies=1,
            available_copies=1,
        )
        req_student.refresh_from_db()
        req_teacher.refresh_from_db()
        self.assertEqual(req_student.status, BookAcquisitionRequest.STATUS_PENDING)
        self.assertEqual(req_teacher.status, BookAcquisitionRequest.STATUS_APPROVED)
        self.assertEqual(PortalNotification.objects.filter(library=self.lib_a).count(), 0)

        # 3. Adding matching Title & Author in lib_a (via Admin book_add view) auto-updates requests & notifies directly
        mail.outbox.clear()
        self.client.force_login(self.admin_a)
        resp = self.client.post(
            reverse("books:book_create"),
            {
                "form_type": "manual",
                "title": "  Designing   Data Intensive Applications ",
                "author": "Martin Kleppmann",
                "isbn": "9781449373320",
                "new_category": "Computer Science",
                "publisher": "O'Reilly",
                "publication_year": "2017",
                "total_copies": "2",
                "shelf_location": "CS-12",
                "price": "1200.00",
            },
        )
        self.assertEqual(resp.status_code, 302)
        added_book = Book.objects.get(owner=self.admin_a, isbn="9781449373320")

        req_student.refresh_from_db()
        req_teacher.refresh_from_db()
        req_cancelled.refresh_from_db()

        self.assertEqual(req_student.status, BookAcquisitionRequest.STATUS_ORDERED)
        self.assertEqual(req_teacher.status, BookAcquisitionRequest.STATUS_ORDERED)
        self.assertEqual(req_cancelled.status, BookAcquisitionRequest.STATUS_CANCELLED)
        self.assertIn("Auto-updated:", req_student.admin_note)

        # Both student and teacher received direct in-app notifications linking to their book catalog
        n_stu = PortalNotification.objects.filter(library=self.lib_a, member=self.student, related_book=added_book)
        n_tch = PortalNotification.objects.filter(library=self.lib_a, member=self.teacher, related_book=added_book)
        self.assertEqual(n_stu.count(), 1)
        self.assertEqual(n_tch.count(), 1)
        self.assertEqual(n_stu.first().link_url, reverse("portal:student_books"))
        self.assertEqual(n_tch.first().link_url, reverse("portal:teacher_books"))
        self.assertFalse(PortalNotification.objects.filter(member=self.cancelled_member).exists())

        # Both received tracked email delivery records + valid rendered emails
        deliveries = list(EmailDelivery.objects.filter(template_key="book_request_added"))
        self.assertEqual(len(deliveries), 2)
        self.assertEqual({d.recipient for d in deliveries}, {"neha.acq@example.com", "arjun.acq@example.com"})
        for d in deliveries:
            _deliver_email_delivery(d.pk)
        recipients = {msg.to[0] for msg in mail.outbox}
        self.assertEqual(recipients, {"neha.acq@example.com", "arjun.acq@example.com"})
        self.assertTrue(all("available in library" in msg.subject for msg in mail.outbox))

        # 4. Re-saving the same Book must NOT duplicate notifications or EmailDelivery records
        mail.outbox.clear()
        added_book.shelf_location = "CS-15"
        added_book.save()
        self.assertEqual(PortalNotification.objects.filter(related_book=added_book).count(), 2)
        self.assertEqual(EmailDelivery.objects.filter(template_key="book_request_added").count(), 2)

    def test_portal_fine_receipt_print_layout_and_tenant_isolation(self):
        from decimal import Decimal
        from finance.models import Fine, Payment
        from portal.services import provision_portal_account
        from transactions.models import Transaction

        book = Book.objects.create(
            owner=self.admin_a,
            title="Basic Electrical Engineering",
            author="B. L. Theraja",
            isbn="9788121924405",
            total_copies=1,
            available_copies=1,
        )
        txn = Transaction.objects.create(
            library=self.lib_a,
            member=self.student,
            book=book,
            issue_date=date.today() - timedelta(days=10),
            due_date=date.today() - timedelta(days=2),
            status=Transaction.STATUS_RETURNED,
        )
        fine = Fine.objects.create(
            library=self.lib_a,
            transaction=txn,
            fine_type=Fine.TYPE_DAMAGE,
            amount=Decimal("650.00"),
            status=Fine.STATUS_PAID,
        )
        payment = Payment.objects.create(
            library=self.lib_a,
            fine=fine,
            amount=Decimal("650.00"),
            method=Payment.METHOD_ONLINE,
            status=Payment.STATUS_SUCCESS,
            receipt_number="RCT-DG-ST-24407519",
            gateway_payment_id="pay_UH8HWA5swKduqr",
            gateway_order_id="order_UH8HIDGoizpVA5",
            book_title=book.title,
            fine_type_snapshot="damage",
        )
        stu_user, pw, _ = provision_portal_account(self.student, library=self.lib_a, send_email=False)
        self.assertTrue(self.client.login(username=stu_user.username, password=pw))

        resp = self.client.get(reverse("portal:fine_receipt", args=[payment.pk]))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("payment_receipt.css", html)
        self.assertIn("pr-actions no-print", html)
        self.assertIn("@media print", html)
        self.assertIn("RCT-DG-ST-24407519", html)
        self.assertIn("Print Receipt", html)
        self.assertIn("Neha Das", html)

        # Another member in the same library cannot open this receipt (404)
        tch_user, tpw, _ = provision_portal_account(self.teacher, library=self.lib_a, send_email=False)
        self.client.logout()
        self.assertTrue(self.client.login(username=tch_user.username, password=tpw))
        self.assertEqual(self.client.get(reverse("portal:fine_receipt", args=[payment.pk])).status_code, 404)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    SECURE_SSL_REDIRECT=False,
)
class ClassroomStudentAccessControlTests(TestCase):
    """Verify the 4 per-classroom Student Access Control toggles & preservation of View/Download Materials."""

    def setUp(self):
        self.plan = Plan.objects.create(
            name="Pro Access Test Plan",
            slug="pro-access-test",
            tier=Plan.TIER_PRO,
            price=1499,
            duration_days=30,
            is_active=True,
            is_draft=False,
            allow_student_portal=True,
            allow_teacher_portal=True,
            allow_member_portal=True,
        )
        self.admin = User.objects.create_user(username="sac_admin", password="Password123!")
        self.library = Library.objects.create(
            user=self.admin,
            library_name="Dooars Campus Library",
            institute_name="Dooars College",
            institute_type="college_library",
            institute_email="sac-lib@example.com",
            address="Main Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.library.rules.is_setup_complete = True
        self.library.rules.save()
        Subscription.objects.create(
            library=self.library,
            plan=self.plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )

        self.teacher = Member.objects.create(
            owner=self.admin,
            member_id="DGTCHSAC01",
            first_name="Ananya",
            last_name="Sen",
            email="ananya.sac@example.com",
            phone="9000011101",
            date_of_birth=date(1986, 5, 10),
            gender="F",
            role="teacher",
            status="active",
        )
        self.other_teacher = Member.objects.create(
            owner=self.admin,
            member_id="DGTCHSAC02",
            first_name="Rohan",
            last_name="Bose",
            email="rohan.sac@example.com",
            phone="9000011102",
            date_of_birth=date(1984, 8, 15),
            gender="M",
            role="teacher",
            status="active",
        )
        self.student_1 = Member.objects.create(
            owner=self.admin,
            member_id="DGSTUSAC01",
            first_name="Priya",
            last_name="Das",
            email="priya.sac@example.com",
            phone="9000011103",
            date_of_birth=date(2004, 3, 20),
            gender="F",
            role="student",
            status="active",
        )
        self.student_2 = Member.objects.create(
            owner=self.admin,
            member_id="DGSTUSAC02",
            first_name="Arjun",
            last_name="Roy",
            email="arjun.sac@example.com",
            phone="9000011104",
            date_of_birth=date(2004, 11, 5),
            gender="M",
            role="student",
            status="active",
        )

        self.teacher_user, self.teacher_pw, _ = provision_portal_account(
            self.teacher, library=self.library, send_email=False
        )
        self.other_teacher_user, self.other_teacher_pw, _ = provision_portal_account(
            self.other_teacher, library=self.library, send_email=False
        )
        self.stu1_user, self.stu1_pw, _ = provision_portal_account(
            self.student_1, library=self.library, send_email=False
        )
        self.stu2_user, self.stu2_pw, _ = provision_portal_account(
            self.student_2, library=self.library, send_email=False
        )

        self.class_a = Classroom.objects.create(
            library=self.library,
            teacher=self.teacher,
            name="Algorithms CS-301",
            subject="Computer Science",
            section="A",
        )
        self.class_b = Classroom.objects.create(
            library=self.library,
            teacher=self.teacher,
            name="Databases CS-302",
            subject="Computer Science",
            section="B",
        )
        ClassroomEnrollment.objects.create(classroom=self.class_a, student=self.student_1)
        ClassroomEnrollment.objects.create(classroom=self.class_a, student=self.student_2)
        ClassroomEnrollment.objects.create(classroom=self.class_b, student=self.student_1)
        ClassroomEnrollment.objects.create(classroom=self.class_b, student=self.student_2)

        self.lecture_note = StudyMaterial.objects.create(
            classroom=self.class_a,
            teacher=self.teacher,
            title="Graph Traversal Lecture Note",
            material_type="note",
            file_data=b"%PDF-1.4\nlecture-note-bytes",
            file_name="graphs.pdf",
            file_mime_type="application/pdf",
            file_size=len(b"%PDF-1.4\nlecture-note-bytes"),
        )
        self.assignment_a = StudyMaterial.objects.create(
            classroom=self.class_a,
            teacher=self.teacher,
            title="Lab 1: Dijkstra Implementation",
            material_type="assignment",
            description="Submit PDF report",
        )
        self.assignment_b = StudyMaterial.objects.create(
            classroom=self.class_b,
            teacher=self.teacher,
            title="Lab 1: B+ Tree Design",
            material_type="assignment",
        )

    def _login(self, user, password):
        self.client.logout()
        self.assertTrue(self.client.login(username=user.username, password=password))

    def test_defaults_and_teacher_access_control_toggles_and_isolation(self):
        # Defaults: all 4 new toggles start enabled without touching existing materials permissions
        self.assertTrue(self.class_a.allow_submit_assignments)
        self.assertTrue(self.class_a.allow_ask_questions)
        self.assertTrue(self.class_a.allow_view_announcements)
        self.assertTrue(self.class_a.allow_view_classmates)

        # Teacher classroom detail renders Student Access Control card cleanly
        self._login(self.teacher_user, self.teacher_pw)
        detail_resp = self.client.get(reverse("portal:teacher_classroom_detail", args=[self.class_a.pk]) + "?tab=access")
        self.assertEqual(detail_resp.status_code, 200)
        detail_html = detail_resp.content.decode("utf-8")
        self.assertIn("Student Access Control", detail_html)
        self.assertIn("View Classroom Materials: Active", detail_html)
        self.assertIn("Download Materials: Active", detail_html)

        # JSON single-toggle off on class_a does NOT affect class_b
        toggle_url_a = reverse("portal:teacher_update_student_access", args=[self.class_a.pk])
        json_resp = self.client.post(
            toggle_url_a,
            data='{"allow_submit_assignments": false, "allow_ask_questions": false}',
            content_type="application/json",
        )
        self.assertEqual(json_resp.status_code, 200)
        self.assertFalse(json_resp.json()["permissions"]["allow_submit_assignments"])
        self.assertFalse(json_resp.json()["permissions"]["allow_ask_questions"])
        self.class_a.refresh_from_db()
        self.class_b.refresh_from_db()
        self.assertFalse(self.class_a.allow_submit_assignments)
        self.assertFalse(self.class_a.allow_ask_questions)
        self.assertTrue(self.class_a.allow_view_announcements)
        self.assertTrue(self.class_a.allow_view_classmates)
        self.assertTrue(self.class_b.allow_submit_assignments)
        self.assertTrue(self.class_b.allow_ask_questions)

        # Standard form POST turns only checked fields ON and unchecked fields OFF
        form_resp = self.client.post(
            toggle_url_a,
            {"allow_view_announcements": "1"},
        )
        self.assertEqual(form_resp.status_code, 302)
        self.class_a.refresh_from_db()
        self.assertFalse(self.class_a.allow_submit_assignments)
        self.assertFalse(self.class_a.allow_ask_questions)
        self.assertTrue(self.class_a.allow_view_announcements)
        self.assertFalse(self.class_a.allow_view_classmates)

        # Cross-teacher cannot modify another teacher's classroom permissions
        self._login(self.other_teacher_user, self.other_teacher_pw)
        cross_resp = self.client.post(toggle_url_a, {"allow_submit_assignments": "1"})
        self.assertEqual(cross_resp.status_code, 404)

    def test_view_and_download_materials_preserved_even_when_all_four_off(self):
        self.class_a.allow_submit_assignments = False
        self.class_a.allow_ask_questions = False
        self.class_a.allow_view_announcements = False
        self.class_a.allow_view_classmates = False
        self.class_a.save()

        self._login(self.stu1_user, self.stu1_pw)

        # Classrooms & Notes cards keep Notes & Materials button and hide disabled feature buttons for class_a
        list_resp = self.client.get(reverse("portal:student_classrooms"))
        self.assertEqual(list_resp.status_code, 200)
        list_body = list_resp.content.decode("utf-8").split('id="dg-portal-page-root"', 1)[1]
        self.assertIn(f"/portal/student/classrooms/{self.class_a.pk}/?tab=materials", list_body)
        self.assertNotIn(f"/portal/student/classrooms/{self.class_a.pk}/?tab=assignments", list_body)
        self.assertNotIn(f"/portal/student/classrooms/{self.class_a.pk}/?tab=questions", list_body)
        self.assertNotIn(f"/portal/student/classrooms/{self.class_a.pk}/?tab=announcements", list_body)
        self.assertNotIn(f"/portal/student/classrooms/{self.class_a.pk}/?tab=classmates", list_body)
        # Classroom B keeps all 4 buttons enabled
        self.assertIn(f"/portal/student/classrooms/{self.class_b.pk}/?tab=assignments", list_body)
        self.assertIn(f"/portal/student/classrooms/{self.class_b.pk}/?tab=classmates", list_body)

        resp = self.client.get(reverse("portal:student_classroom_detail", args=[self.class_a.pk]))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8").split('id="dg-portal-page-root"', 1)[1]

        # Existing View Classroom Materials remains intact
        self.assertIn("Graph Traversal Lecture Note", body)
        self.assertIn("graphs.pdf", body)

        # Existing Download Materials remains intact
        dl = self.client.get(reverse("portal:student_download_material", args=[self.lecture_note.pk]))
        self.assertEqual(dl.status_code, 200)
        self.assertEqual(dl.content, b"%PDF-1.4\nlecture-note-bytes")

        # All 4 disabled feature buttons & sections must be absent from class_a HTML, and direct tab routes return 403
        self.assertNotIn("?tab=assignments", body)
        self.assertNotIn("?tab=questions", body)
        self.assertNotIn("?tab=announcements", body)
        self.assertNotIn("?tab=classmates", body)
        for blocked_tab in ("assignments", "questions", "announcements", "classmates"):
            self.assertEqual(
                self.client.get(reverse("portal:student_classroom_detail", args=[self.class_a.pk]) + f"?tab={blocked_tab}").status_code,
                403,
            )

    def test_submit_assignments_toggle_and_enforcement(self):
        from .models import AssignmentSubmission

        self._login(self.stu1_user, self.stu1_pw)
        detail_url_a = reverse("portal:student_classroom_detail", args=[self.class_a.pk])
        resp = self.client.get(detail_url_a + "?tab=assignments")
        self.assertEqual(resp.status_code, 200)
        resp_html = resp.content.decode("utf-8")
        self.assertIn("Lab 1: Dijkstra Implementation", resp_html)
        self.assertIn("scd-dropzone", resp_html)

        submit_url = reverse("portal:student_submit_assignment", args=[self.class_a.pk, self.assignment_a.pk])
        uploaded = SimpleUploadedFile("dijkstra.pdf", b"%PDF-1.4\nmy-solution", content_type="application/pdf")
        sub_resp = self.client.post(
            submit_url,
            {"submission_file": uploaded, "submission_note": "Completed all test cases"},
        )
        self.assertEqual(sub_resp.status_code, 302)
        self.assertIn("?tab=assignments", sub_resp.url)
        submission = AssignmentSubmission.objects.get(material=self.assignment_a, student=self.student_1)
        self.assertEqual(submission.file_name, "dijkstra.pdf")

        # Student & Teacher can download submission when enabled; Teacher sees it in detail view
        self.assertEqual(
            self.client.get(reverse("portal:student_download_submission", args=[submission.pk])).status_code,
            200,
        )
        self._login(self.teacher_user, self.teacher_pw)
        t_resp = self.client.get(reverse("portal:teacher_classroom_detail", args=[self.class_a.pk]) + "?tab=submissions")
        self.assertContains(t_resp, "dijkstra.pdf")
        self.assertEqual(
            self.client.get(reverse("portal:teacher_download_submission", args=[submission.pk])).status_code,
            200,
        )

        # Turn OFF allow_submit_assignments on class_a -> student blocked cleanly with 403
        self.class_a.allow_submit_assignments = False
        self.class_a.save()

        self._login(self.stu1_user, self.stu1_pw)
        blocked_default = self.client.get(detail_url_a)
        self.assertNotIn("?tab=assignments", blocked_default.content.decode("utf-8"))
        self.assertEqual(self.client.get(detail_url_a + "?tab=assignments").status_code, 403)

        forged_upload = SimpleUploadedFile("late.pdf", b"%PDF-1.4\nlate", content_type="application/pdf")
        forged_post = self.client.post(submit_url, {"submission_file": forged_upload})
        self.assertEqual(forged_post.status_code, 403)
        self.assertEqual(
            self.client.get(reverse("portal:student_download_submission", args=[submission.pk])).status_code,
            403,
        )

        # Classroom B stays unaffected
        resp_b = self.client.get(reverse("portal:student_classroom_detail", args=[self.class_b.pk]) + "?tab=assignments")
        self.assertContains(resp_b, "Lab 1: B+ Tree Design")

    def test_ask_questions_announcements_and_classmates_toggles(self):
        from .models import ClassroomAnnouncement, ClassroomQuestion

        # 1. Announcements: teacher posts, student sees on dedicated ?tab=announcements page
        self._login(self.teacher_user, self.teacher_pw)
        post_ann = self.client.post(
            reverse("portal:teacher_post_announcement", args=[self.class_a.pk]),
            {"title": "Midterm Date Fixed", "message": "Midterm exam will be held on Monday at 10 AM."},
        )
        self.assertEqual(post_ann.status_code, 302)
        ann = ClassroomAnnouncement.objects.get(classroom=self.class_a)

        # 2. Ask Questions: student asks, teacher replies, student sees reply on ?tab=questions page
        self._login(self.stu1_user, self.stu1_pw)
        q_resp = self.client.post(
            reverse("portal:student_ask_question", args=[self.class_a.pk]),
            {"question_text": "Should we handle negative edge weights?"},
        )
        self.assertEqual(q_resp.status_code, 302)
        self.assertIn("?tab=discussions", q_resp.url)
        q_obj = ClassroomQuestion.objects.get(classroom=self.class_a, student=self.student_1)

        self._login(self.teacher_user, self.teacher_pw)
        r_resp = self.client.post(
            reverse("portal:teacher_reply_question", args=[q_obj.pk]),
            {"teacher_reply": "Only non-negative weights for Lab 1."},
        )
        self.assertEqual(r_resp.status_code, 302)

        # 3. Student sees each dedicated page cleanly via its button URL
        self._login(self.stu1_user, self.stu1_pw)
        detail_url_a = reverse("portal:student_classroom_detail", args=[self.class_a.pk])

        ann_page = self.client.get(detail_url_a + "?tab=announcements")
        self.assertEqual(ann_page.status_code, 200)
        self.assertIn("Midterm Date Fixed", ann_page.content.decode("utf-8").split('id="dg-portal-page-root"', 1)[1])

        q_page = self.client.get(detail_url_a + "?tab=questions")
        q_body = q_page.content.decode("utf-8").split('id="dg-portal-page-root"', 1)[1]
        self.assertIn("Should we handle negative edge weights?", q_body)
        self.assertIn("Only non-negative weights for Lab 1.", q_body)

        mates_page = self.client.get(detail_url_a + "?tab=classmates")
        mates_body = mates_page.content.decode("utf-8").split('id="dg-portal-page-root"', 1)[1]
        self.assertIn("Arjun Roy", mates_body)
        self.assertIn("DGSTUSAC02", mates_body)

        # 4. Turn OFF Ask Questions, View Announcements, View Classmates on class_a
        self.class_a.allow_ask_questions = False
        self.class_a.allow_view_announcements = False
        self.class_a.allow_view_classmates = False
        self.class_a.save()

        page_off = self.client.get(detail_url_a)
        body_off = page_off.content.decode("utf-8").split('id="dg-portal-page-root"', 1)[1]
        self.assertNotIn("?tab=questions", body_off)
        self.assertNotIn("?tab=announcements", body_off)
        self.assertNotIn("?tab=classmates", body_off)
        self.assertNotIn("Midterm Date Fixed", body_off)
        self.assertNotIn("Should we handle negative edge weights?", body_off)
        self.assertNotIn("Only non-negative weights for Lab 1.", body_off)
        self.assertNotIn("Arjun Roy", body_off)
        self.assertNotIn("DGSTUSAC02", body_off)

        for tab in ("questions", "announcements", "classmates"):
            self.assertEqual(self.client.get(detail_url_a + f"?tab={tab}").status_code, 403)

        # Forged POST to ask question returns 403
        forged_q = self.client.post(
            reverse("portal:student_ask_question", args=[self.class_a.pk]),
            {"question_text": "Bypass attempt question"},
        )
        self.assertEqual(forged_q.status_code, 403)

        # Teacher can delete announcement cleanly
        self._login(self.teacher_user, self.teacher_pw)
        del_ann = self.client.post(reverse("portal:teacher_delete_announcement", args=[ann.pk]))
        self.assertEqual(del_ann.status_code, 302)
        self.assertFalse(ClassroomAnnouncement.objects.filter(pk=ann.pk).exists())

    def test_live_notification_fragment_never_leaks_next_or_renders_unstyled_page(self):
        live_url = reverse("portal:notifications_live_fragment")
        home_url = reverse("portal:student_dashboard")
        classroom_url = reverse("portal:student_classroom_detail", args=[self.class_a.pk]) + "?tab=announcements"

        self._login(self.teacher_user, self.teacher_pw)
        self.client.post(
            reverse("portal:teacher_post_announcement", args=[self.class_a.pk]),
            {"title": "Lab Schedule Update", "message": "Bring your lab notebooks tomorrow."},
        )

        self._login(self.stu1_user, self.stu1_pw)

        # Direct browser navigation to /portal/notifications/live/ redirects cleanly instead of unstyled HTML
        direct_resp = self.client.get(live_url)
        self.assertEqual(direct_resp.status_code, 302)
        self.assertEqual(direct_resp.url, home_url)

        # AJAX live-sync fetch returns fragment with Mark-all-read next pointing to active page (never live_url)
        ajax_resp = self.client.get(
            live_url,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_REFERER=classroom_url,
        )
        self.assertEqual(ajax_resp.status_code, 200)
        frag_html = ajax_resp.content.decode("utf-8")
        self.assertIn("Mark all read", frag_html)
        self.assertNotIn(f'value="{live_url}"', frag_html)
        self.assertIn(f'value="{classroom_url}"', frag_html)

        # Even if a stale form submits next=/portal/notifications/live/, Mark all read safely redirects away
        mark_resp = self.client.post(
            reverse("portal:notifications_read_all"),
            {"next": live_url},
            HTTP_REFERER=classroom_url,
        )
        self.assertEqual(mark_resp.status_code, 302)
        self.assertEqual(mark_resp.url, classroom_url)


class ClassroomEnhancementTests(TestCase):
    def setUp(self):
        from accounts.models import Library, LibraryRuleSettings
        from members.models import Member
        from portal.models import Classroom, ClassroomEnrollment, ClassroomSubject, ClassroomTeacherAssignment
        from subscriptions.models import Plan, Subscription

        self.admin_user = User.objects.create_user(username="cls_enh_admin", email="clsadmin@test.local", password="!")
        self.library = Library.objects.create(
            user=self.admin_user,
            library_name="Enhancement College",
            institute_type="Institution",
            institute_email="clsadmin@test.local",
            address="Academic Block",
        )
        LibraryRuleSettings.objects.update_or_create(library=self.library, defaults={"is_setup_complete": True})

        self.pro_plan = Plan.objects.create(
            name="Pro", slug="pro", tier=Plan.TIER_PRO, price=Decimal("1499.00"),
            duration_days=30, is_active=True, is_draft=False,
            allow_student_portal=True, allow_teacher_portal=True, allow_advance_booking=True,
        )
        Subscription.objects.create(
            library=self.library, plan=self.pro_plan, status=Subscription.STATUS_ACTIVE,
            start_date=date.today(), expiry_date=date.today() + timedelta(days=30),
        )

        self.teacher_a = Member.objects.create(
            owner=self.admin_user, first_name="Math", last_name="Teacher",
            email="math.teacher@test.local", phone="9000001001", date_of_birth=date(1985, 5, 1),
            role="teacher", status="active",
        )
        self.teacher_b = Member.objects.create(
            owner=self.admin_user, first_name="English", last_name="Teacher",
            email="eng.teacher@test.local", phone="9000001002", date_of_birth=date(1987, 6, 1),
            role="teacher", status="active",
        )
        self.student_1 = Member.objects.create(
            owner=self.admin_user, first_name="Alice", last_name="Sen",
            email="alice@test.local", phone="9000002001", date_of_birth=date(2005, 3, 10),
            role="student", status="active", roll_number="101",
        )
        self.student_2 = Member.objects.create(
            owner=self.admin_user, first_name="Bob", last_name="Das",
            email="bob@test.local", phone="9000002002", date_of_birth=date(2005, 4, 10),
            role="student", status="active", roll_number="102",
        )
        self.student_outsider = Member.objects.create(
            owner=self.admin_user, first_name="Outsider", last_name="Roy",
            email="outsider@test.local", phone="9000002003", date_of_birth=date(2005, 5, 10),
            role="student", status="active", roll_number="103",
        )

        self.teacher_a_user, self.teacher_a_pw, _ = provision_portal_account(
            self.teacher_a, library=self.library, send_email=False
        )
        self.teacher_b_user, self.teacher_b_pw, _ = provision_portal_account(
            self.teacher_b, library=self.library, send_email=False
        )
        self.stu1_user, self.stu1_pw, _ = provision_portal_account(
            self.student_1, library=self.library, send_email=False
        )
        self.stu2_user, self.stu2_pw, _ = provision_portal_account(
            self.student_2, library=self.library, send_email=False
        )
        self.out_user, self.out_pw, _ = provision_portal_account(
            self.student_outsider, library=self.library, send_email=False
        )

        self.classroom = Classroom.objects.create(
            library=self.library, teacher=self.teacher_a, name="BSc Sem 1", subject="Mathematics", section="A"
        )
        self.subj_math = ClassroomSubject.objects.create(library=self.library, classroom=self.classroom, name="Mathematics", code="MATH1")
        self.subj_eng = ClassroomSubject.objects.create(library=self.library, classroom=self.classroom, name="English", code="ENG1")
        ClassroomTeacherAssignment.objects.create(classroom=self.classroom, teacher=self.teacher_a, subject=self.subj_math)
        ClassroomTeacherAssignment.objects.create(classroom=self.classroom, teacher=self.teacher_b, subject=self.subj_eng)
        ClassroomEnrollment.objects.create(classroom=self.classroom, student=self.student_1)
        ClassroomEnrollment.objects.create(classroom=self.classroom, student=self.student_2)

    def _login(self, user, pw):
        self.client.logout()
        self.client.force_login(user)

    def test_physical_and_online_schedule_separation_and_student_isolation(self):
        from portal.models import ClassroomSchedule

        self._login(self.teacher_a_user, self.teacher_a_pw)
        today_str = date.today().isoformat()

        # 1. Physical schedule succeeds WITHOUT meeting_link and forbids meeting details
        phys_resp = self.client.post(
            reverse("portal:teacher_save_schedule", args=[self.classroom.pk]),
            {
                "title": "Calculus Lecture",
                "subject": self.subj_math.pk,
                "teacher": self.teacher_a.pk,
                "class_mode": "physical",
                "class_date": today_str,
                "start_time": "10:00",
                "end_time": "11:00",
                "location": "North Campus",
                "building_name": "Science Block",
                "room_number": "204",
                "floor": "2nd",
                "meeting_link": "https://zoom.us/j/12345",
            },
        )
        self.assertEqual(phys_resp.status_code, 302)
        phys_sched = ClassroomSchedule.objects.get(classroom=self.classroom, class_mode="physical")
        self.assertEqual(phys_sched.meeting_link, "")
        self.assertEqual(phys_sched.room_number, "204")

        # 2. Online schedule with meeting link works cleanly
        online_resp = self.client.post(
            reverse("portal:teacher_save_schedule", args=[self.classroom.pk]),
            {
                "subject": self.subj_math.pk,
                "teacher": self.teacher_a.pk,
                "class_mode": "online",
                "class_date": today_str,
                "start_time": "14:00",
                "end_time": "15:00",
                "meeting_platform": "google_meet",
                "meeting_title": "Algebra Live Doubt Session",
                "meeting_link": "https://meet.google.com/abc-defg-hij",
                "location": "ShouldBeCleared",
            },
        )
        self.assertEqual(online_resp.status_code, 302)
        online_sched = ClassroomSchedule.objects.get(classroom=self.classroom, class_mode="online")
        self.assertEqual(online_sched.location, "")
        self.assertEqual(online_sched.meeting_link, "https://meet.google.com/abc-defg-hij")

        # 3. Teacher A cannot schedule English (Teacher B's subject) -> 403
        unauth_sched = self.client.post(
            reverse("portal:teacher_save_schedule", args=[self.classroom.pk]),
            {
                "subject": self.subj_eng.pk,
                "teacher": self.teacher_a.pk,
                "class_mode": "physical",
                "class_date": today_str,
                "start_time": "12:00",
                "end_time": "13:00",
                "location": "Hall",
                "room_number": "101",
            },
        )
        self.assertIn(unauth_sched.status_code, (302, 403))
        self.assertFalse(ClassroomSchedule.objects.filter(subject=self.subj_eng).exists())

        # 4. Enrolled student sees Daily & Weekly schedule: Physical shows room without Join, Online shows Join button
        self._login(self.stu1_user, self.stu1_pw)
        sched_html = self.client.get(
            reverse("portal:student_classroom_detail", args=[self.classroom.pk]) + f"?tab=schedule&sview=weekly&sdate={today_str}"
        ).content.decode("utf-8")
        self.assertIn("North Campus", sched_html)
        self.assertIn("Room 204", sched_html)
        self.assertNotIn("https://zoom.us/j/12345", sched_html)
        self.assertIn("https://meet.google.com/abc-defg-hij", sched_html)
        self.assertIn("Algebra Live Doubt Session", sched_html)
        self.assertIn("Join Online Class", sched_html)

        # 5. Non-enrolled student is blocked with 404
        self._login(self.out_user, self.out_pw)
        self.assertEqual(
            self.client.get(reverse("portal:student_classroom_detail", args=[self.classroom.pk]) + "?tab=schedule").status_code,
            404,
        )

    def test_draft_announcements_discussions_and_bulk_excel_multi_teacher_results(self):
        import io
        import openpyxl
        from portal.models import ClassroomAnnouncement, ClassroomResultAssessment, ClassroomResultMark, ClassroomResultSubject

        # Draft announcement hidden from students; Published visible
        self._login(self.teacher_b_user, self.teacher_b_pw)
        self.client.post(
            reverse("portal:teacher_post_announcement", args=[self.classroom.pk]),
            {"title": "Secret Draft Notice", "message": "Do not reveal yet.", "status": "draft"},
        )
        self.client.post(
            reverse("portal:teacher_post_announcement", args=[self.classroom.pk]),
            {"title": "Welcome Notice", "message": "Classes begin Monday.", "status": "published", "is_pinned": "1"},
        )
        self._login(self.stu1_user, self.stu1_pw)
        ann_html = self.client.get(reverse("portal:student_classroom_detail", args=[self.classroom.pk]) + "?tab=announcements").content.decode("utf-8")
        self.assertIn("Welcome Notice", ann_html)
        self.assertNotIn("Secret Draft Notice", ann_html)

        # Admin creates Draft Assessment with both Math & English
        self._login(self.admin_user, "!")
        create_res = self.client.post(
            reverse("portal:teacher_result_create", args=[self.classroom.pk]),
            {
                "academic_session": "2026-2027",
                "exam_name": "Semester 1 Final",
                "result_type": "semester_result",
                "term_or_semester": "Sem 1",
                "subject_ids": [str(self.subj_math.pk), str(self.subj_eng.pk)],
                f"max_marks_{self.subj_math.pk}": "100",
                f"passing_marks_{self.subj_math.pk}": "35",
                f"max_marks_{self.subj_eng.pk}": "100",
                f"passing_marks_{self.subj_eng.pk}": "35",
            },
        )
        self.assertEqual(create_res.status_code, 302)
        assess = ClassroomResultAssessment.objects.get(classroom=self.classroom, exam_name="Semester 1 Final")
        self.assertEqual(assess.status, ClassroomResultAssessment.STATUS_DRAFT)

        # Draft results hidden from students
        self._login(self.stu1_user, self.stu1_pw)
        res_draft_html = self.client.get(reverse("portal:student_classroom_detail", args=[self.classroom.pk]) + "?tab=results").content.decode("utf-8")
        self.assertNotIn("Semester 1 Final", res_draft_html)

        rs_math = ClassroomResultSubject.objects.get(assessment=assess, classroom_subject=self.subj_math)
        rs_eng = ClassroomResultSubject.objects.get(assessment=assess, classroom_subject=self.subj_eng)

        # Download dynamic Excel template and inspect enrolled students + blank marks
        self._login(self.teacher_a_user, self.teacher_a_pw)
        tpl_resp = self.client.get(reverse("portal:teacher_result_excel_template", args=[assess.pk]))
        self.assertEqual(tpl_resp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(tpl_resp.content))
        ws = wb["Marks Entry"]
        headers = [ws.cell(row=5, column=c).value for c in range(1, ws.max_column + 1)]
        math_col = next(i + 1 for i, h in enumerate(headers) if f"[SUB:{rs_math.pk}]" in str(h or ""))
        eng_col = next(i + 1 for i, h in enumerate(headers) if f"[SUB:{rs_eng.pk}]" in str(h or ""))

        # Case 1: Invalid upload (Teacher A tries to enter Teacher B's English mark OR out-of-range mark) -> blocked, nothing saved!
        for r in range(7, ws.max_row + 1):
            ws.cell(row=r, column=eng_col).value = 80
        bad_buf = io.BytesIO()
        wb.save(bad_buf)
        bad_buf.seek(0)
        bad_upload = SimpleUploadedFile("bad_marks.xlsx", bad_buf.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.client.post(reverse("portal:teacher_result_excel_upload", args=[assess.pk]), {"excel_file": bad_upload})
        confirm_blocked = self.client.post(reverse("portal:teacher_result_excel_confirm", args=[assess.pk]))
        self.assertEqual(confirm_blocked.status_code, 302)
        self.assertFalse(ClassroomResultMark.objects.filter(assessment=assess).exists())

        # Case 2: Valid upload by Teacher A (Math ONLY, English cells blank) -> saves Math marks cleanly
        wb2 = openpyxl.load_workbook(io.BytesIO(tpl_resp.content))
        ws2 = wb2["Marks Entry"]
        for r in range(7, ws2.max_row + 1):
            sid = ws2.cell(row=r, column=1).value
            ws2.cell(row=r, column=math_col).value = 88 if sid == self.student_1.member_id else 72
        good_buf = io.BytesIO()
        wb2.save(good_buf)
        good_buf.seek(0)
        good_upload = SimpleUploadedFile("math_marks.xlsx", good_buf.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.client.post(reverse("portal:teacher_result_excel_upload", args=[assess.pk]), {"excel_file": good_upload})
        self.client.post(reverse("portal:teacher_result_excel_confirm", args=[assess.pk]))

        rs_math = ClassroomResultSubject.objects.get(assessment=assess, classroom_subject=self.subj_math)
        rs_eng = ClassroomResultSubject.objects.get(assessment=assess, classroom_subject=self.subj_eng)
        self.assertEqual(ClassroomResultMark.objects.get(assessment=assess, result_subject=rs_math, student=self.student_1).marks_obtained, Decimal("88.00"))
        self.assertFalse(ClassroomResultMark.objects.filter(assessment=assess, result_subject=rs_eng).exists())

        # Case 3: Teacher B uploads English marks -> preserves Teacher A's Math marks intact!
        self._login(self.teacher_b_user, self.teacher_b_pw)
        wb3 = openpyxl.load_workbook(io.BytesIO(tpl_resp.content))
        ws3 = wb3["Marks Entry"]
        for r in range(7, ws3.max_row + 1):
            sid = ws3.cell(row=r, column=1).value
            ws3.cell(row=r, column=eng_col).value = 76 if sid == self.student_1.member_id else 64
        eng_buf = io.BytesIO()
        wb3.save(eng_buf)
        eng_buf.seek(0)
        eng_upload = SimpleUploadedFile("eng_marks.xlsx", eng_buf.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.client.post(reverse("portal:teacher_result_excel_upload", args=[assess.pk]), {"excel_file": eng_upload})
        self.client.post(reverse("portal:teacher_result_excel_confirm", args=[assess.pk]))
        self.assertEqual(ClassroomResultMark.objects.get(assessment=assess, result_subject=rs_math, student=self.student_1).marks_obtained, Decimal("88.00"))
        self.assertEqual(ClassroomResultMark.objects.get(assessment=assess, result_subject=rs_eng, student=self.student_1).marks_obtained, Decimal("76.00"))

        # Admin publishes result -> Student 1 sees their own result, never Student 2's marks
        self._login(self.admin_user, "!")
        self.client.post(reverse("portal:teacher_result_publish", args=[assess.pk]))
        assess.refresh_from_db()
        self.assertEqual(assess.status, ClassroomResultAssessment.STATUS_PUBLISHED)

        self._login(self.stu1_user, self.stu1_pw)
        stu1_res_html = self.client.get(reverse("portal:student_classroom_detail", args=[self.classroom.pk]) + "?tab=results").content.decode("utf-8")
        self.assertIn("Semester 1 Final", stu1_res_html)
        self.assertIn("88.00", stu1_res_html)
        self.assertIn("76.00", stu1_res_html)
        self.assertIn("82.00%", stu1_res_html)
        self.assertNotIn("72.00", stu1_res_html)

        # Result detail page hides Bulk Excel Upload & Validation UI while preserving Marks Entry Matrix
        self._login(self.teacher_a_user, self.teacher_a_pw)
        rd_html = self.client.get(reverse("portal:teacher_result_detail", args=[assess.pk])).content.decode("utf-8")
        self.assertNotIn("Bulk Excel Marks Upload", rd_html)
        self.assertNotIn("Download Excel Template", rd_html)
        self.assertIn("Marks Entry Matrix", rd_html)
        # Published result hides Delete button and rejects POST delete (403)
        self.assertNotIn(reverse("portal:teacher_result_delete", args=[assess.pk]), rd_html)
        self._login(self.admin_user, "!")
        pub_del_resp = self.client.post(reverse("portal:teacher_result_delete", args=[assess.pk]))
        self.assertEqual(pub_del_resp.status_code, 403)
        self.assertTrue(ClassroomResultAssessment.objects.filter(pk=assess.pk).exists())

        # Draft result shows Delete button and CAN be deleted while status is Draft
        self._login(self.teacher_a_user, self.teacher_a_pw)
        self.client.post(
            reverse("portal:teacher_result_create", args=[self.classroom.pk]),
            {
                "academic_session": "2026-2027",
                "exam_name": "Deletable Unit Quiz",
                "result_type": "term_result",
                "subject_ids": [str(self.subj_math.pk)],
                f"max_marks_{self.subj_math.pk}": "50",
                f"passing_marks_{self.subj_math.pk}": "18",
            },
        )
        draft_quiz = ClassroomResultAssessment.objects.get(classroom=self.classroom, exam_name="Deletable Unit Quiz")
        draft_del_url = reverse("portal:teacher_result_delete", args=[draft_quiz.pk])
        draft_list_html = self.client.get(reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + "?tab=results").content.decode("utf-8")
        self.assertIn(draft_del_url, draft_list_html)
        draft_detail_html = self.client.get(reverse("portal:teacher_result_detail", args=[draft_quiz.pk])).content.decode("utf-8")
        self.assertIn(draft_del_url, draft_detail_html)
        # Subject teacher B who didn't create it cannot delete Teacher A's draft (403)
        self._login(self.teacher_b_user, self.teacher_b_pw)
        self.assertEqual(self.client.post(draft_del_url).status_code, 403)
        self.assertTrue(ClassroomResultAssessment.objects.filter(pk=draft_quiz.pk).exists())
        # Creator (Teacher A) CAN delete their Draft result
        self._login(self.teacher_a_user, self.teacher_a_pw)
        del_ok_resp = self.client.post(draft_del_url)
        self.assertEqual(del_ok_resp.status_code, 302)
        self.assertFalse(ClassroomResultAssessment.objects.filter(pk=draft_quiz.pk).exists())

    def test_class_schedule_management_edit_conflicts_filters_and_security(self):
        from pathlib import Path
        from django.conf import settings
        from portal.models import Classroom, ClassroomSchedule, ClassroomSubject, ClassroomTeacherAssignment

        today = date.today()
        tomorrow = today + timedelta(days=1)
        yesterday = today - timedelta(days=1)

        # Create a second classroom in the same institution to test cross-classroom teacher conflicts
        cls2 = Classroom.objects.create(
            library=self.library,
            teacher=self.teacher_a,
            name="Physics Honors Batch B",
            subject="Physics",
            section="B",
        )
        subj_phy = ClassroomSubject.objects.create(library=self.library, classroom=cls2, name="Physics")
        ClassroomTeacherAssignment.objects.create(classroom=cls2, teacher=self.teacher_a, subject=subj_phy)

        self._login(self.teacher_a_user, self.teacher_a_pw)

        # 1. Invalid End Time <= Start Time rejected
        bad_time = self.client.post(
            reverse("portal:teacher_save_schedule", args=[self.classroom.pk]),
            {
                "subject": self.subj_math.pk,
                "teacher": self.teacher_a.pk,
                "class_mode": "physical",
                "class_date": tomorrow.isoformat(),
                "start_time": "11:00",
                "end_time": "10:00",
                "location": "Main Block",
                "room_number": "105",
            },
        )
        self.assertEqual(bad_time.status_code, 302)
        self.assertFalse(ClassroomSchedule.objects.filter(classroom=self.classroom, class_date=tomorrow).exists())

        # 2. Invalid Online Meeting Link rejected
        bad_link = self.client.post(
            reverse("portal:teacher_save_schedule", args=[self.classroom.pk]),
            {
                "subject": self.subj_math.pk,
                "teacher": self.teacher_a.pk,
                "class_mode": "online",
                "class_date": tomorrow.isoformat(),
                "start_time": "09:00",
                "end_time": "10:00",
                "meeting_platform": "zoom",
                "meeting_title": "Bad Link Class",
                "meeting_link": "javascript:alert(1)",
            },
        )
        self.assertEqual(bad_link.status_code, 302)
        self.assertFalse(ClassroomSchedule.objects.filter(meeting_title="Bad Link Class").exists())

        # 3. Create valid Physical Class & Online Class
        self.client.post(
            reverse("portal:teacher_save_schedule", args=[self.classroom.pk]),
            {
                "subject": self.subj_math.pk,
                "teacher": self.teacher_a.pk,
                "class_mode": "physical",
                "class_date": tomorrow.isoformat(),
                "start_time": "10:00",
                "end_time": "11:00",
                "location": "Main Campus",
                "room_number": "301",
                "instructions": "Bring calculator",
            },
        )
        phys = ClassroomSchedule.objects.get(classroom=self.classroom, class_date=tomorrow, start_time="10:00:00")

        # 4. Same Teacher overlapping time in ANOTHER classroom -> blocked!
        teacher_conflict = self.client.post(
            reverse("portal:teacher_save_schedule", args=[cls2.pk]),
            {
                "subject": subj_phy.pk,
                "teacher": self.teacher_a.pk,
                "class_mode": "online",
                "class_date": tomorrow.isoformat(),
                "start_time": "10:30",
                "end_time": "11:30",
                "meeting_platform": "google_meet",
                "meeting_title": "Conflicting Teacher Online Class",
                "meeting_link": "https://meet.google.com/xyz-abcd-efg",
            },
        )
        self.assertEqual(teacher_conflict.status_code, 302)
        self.assertFalse(ClassroomSchedule.objects.filter(classroom=cls2, class_date=tomorrow).exists())

        # 5. Same Classroom duplicate / overlapping slot (even by Admin/Teacher B) -> blocked!
        self._login(self.admin_user, "!")
        cls_dup = self.client.post(
            reverse("portal:teacher_save_schedule", args=[self.classroom.pk]),
            {
                "subject": self.subj_eng.pk,
                "teacher": self.teacher_b.pk,
                "class_mode": "physical",
                "class_date": tomorrow.isoformat(),
                "start_time": "10:15",
                "end_time": "10:45",
                "location": "Main Campus",
                "room_number": "302",
            },
        )
        self.assertEqual(cls_dup.status_code, 302)
        self.assertEqual(ClassroomSchedule.objects.filter(classroom=self.classroom, class_date=tomorrow).count(), 1)

        # 6. Edit existing schedule (does NOT conflict with itself)
        self._login(self.teacher_a_user, self.teacher_a_pw)
        edit_resp = self.client.post(
            reverse("portal:teacher_save_schedule", args=[self.classroom.pk]),
            {
                "schedule_id": str(phys.pk),
                "subject": self.subj_math.pk,
                "teacher": self.teacher_a.pk,
                "class_mode": "physical",
                "class_date": tomorrow.isoformat(),
                "start_time": "10:00",
                "end_time": "11:15",
                "location": "East Annex",
                "building_name": "Block B",
                "floor": "1st",
                "room_number": "305",
                "instructions": "Updated room",
            },
        )
        self.assertEqual(edit_resp.status_code, 302)
        phys.refresh_from_db()
        self.assertEqual(phys.location, "East Annex")
        self.assertEqual(phys.room_number, "305")
        self.assertEqual(phys.end_time.strftime("%H:%M"), "11:15")

        # Past completed online class for Previous / Completed status & filtering tests
        past_online = ClassroomSchedule.objects.create(
            library=self.library,
            classroom=self.classroom,
            subject=self.subj_math,
            subject_name=self.subj_math.name,
            teacher=self.teacher_a,
            class_mode=ClassroomSchedule.MODE_ONLINE,
            class_date=yesterday,
            start_time="08:00",
            end_time="09:00",
            meeting_platform=ClassroomSchedule.PLATFORM_ZOOM,
            meeting_title="Past Recap Session",
            meeting_link="https://zoom.us/j/99887766",
            instructions="Reviewed notes",
        )
        self.assertEqual(past_online.effective_status, ClassroomSchedule.STATUS_COMPLETED)

        # 7. Teacher filters (Upcoming vs Previous, Date, Subject) & Edit button rendered
        upcoming_html = self.client.get(
            reverse("portal:teacher_classroom_detail", args=[self.classroom.pk])
            + f"?sc_period=upcoming&sc_date={tomorrow.isoformat()}&sc_subject={self.subj_math.pk}"
        ).content.decode("utf-8")
        self.assertIn("East Annex", upcoming_html)
        self.assertIn("tcd-sched-edit-btn", upcoming_html)
        self.assertNotIn("Past Recap Session", upcoming_html)

        prev_html = self.client.get(
            reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + "?sc_period=previous"
        ).content.decode("utf-8")
        self.assertIn("Past Recap Session", prev_html)
        self.assertNotIn("East Annex", prev_html)

        # 8. Unauthorized Teacher (Teacher B cannot cancel or delete Teacher A's Math schedule) & Student cannot POST schedule
        self._login(self.teacher_b_user, self.teacher_b_pw)
        unauth_action = self.client.post(
            reverse("portal:teacher_schedule_action", args=[phys.pk]),
            {"action": "cancel"},
        )
        self.assertEqual(unauth_action.status_code, 403)
        phys.refresh_from_db()
        self.assertEqual(phys.status, ClassroomSchedule.STATUS_UPCOMING)

        self._login(self.stu1_user, self.stu1_pw)
        self.assertEqual(
            self.client.post(reverse("portal:teacher_schedule_action", args=[phys.pk]), {"action": "cancel"}).status_code,
            404,
        )

        # 9. Cancel frees slot & hides Join Online Class link cleanly
        self._login(self.admin_user, "!")
        online_sched = ClassroomSchedule.objects.create(
            library=self.library,
            classroom=self.classroom,
            subject=self.subj_eng,
            subject_name=self.subj_eng.name,
            teacher=self.teacher_b,
            class_mode=ClassroomSchedule.MODE_ONLINE,
            class_date=tomorrow,
            start_time="15:00",
            end_time="16:00",
            meeting_platform=ClassroomSchedule.PLATFORM_TEAMS,
            meeting_title="English Grammar Live",
            meeting_link="https://teams.microsoft.com/l/meetup-join/eng123",
        )
        self.client.post(reverse("portal:teacher_schedule_action", args=[online_sched.pk]), {"action": "cancel"})
        online_sched.refresh_from_db()
        self.assertEqual(online_sched.effective_status, ClassroomSchedule.STATUS_CANCELLED)

        # Student sees Physical schedule, subject filter works, and Cancelled online schedule does NOT expose Join button
        self._login(self.stu1_user, self.stu1_pw)
        stu_math_html = self.client.get(
            reverse("portal:student_classroom_detail", args=[self.classroom.pk])
            + f"?tab=schedule&sview=daily&sdate={tomorrow.isoformat()}&ssubj={self.subj_math.pk}"
        ).content.decode("utf-8")
        self.assertIn("East Annex", stu_math_html)
        self.assertIn("Room 305", stu_math_html)
        self.assertNotIn("English Grammar Live", stu_math_html)

        stu_eng_html = self.client.get(
            reverse("portal:student_classroom_detail", args=[self.classroom.pk])
            + f"?tab=schedule&sview=daily&sdate={tomorrow.isoformat()}"
        ).content.decode("utf-8")
        self.assertIn("English Grammar Live", stu_eng_html)
        self.assertIn("Cancelled", stu_eng_html)
        self.assertNotIn("https://teams.microsoft.com/l/meetup-join/eng123", stu_eng_html)

        # 10. Tenant Isolation + Mobile layout responsive checks
        other_user = User.objects.create_user("sched_other_admin", password="!")
        other_lib = Library.objects.create(
            user=other_user,
            library_name="Other Inst Lib",
            institute_name="Other Inst",
            institute_type="Institution",
            institute_email="other.sched@example.test",
            address="Road 2",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        from accounts.models import LibraryRuleSettings as _LRS
        _LRS.objects.update_or_create(library=other_lib, defaults={"is_setup_complete": True})
        self._login(other_user, "!")
        cross_del = self.client.post(reverse("portal:teacher_schedule_action", args=[phys.pk]), {"action": "delete"})
        self.assertIn(cross_del.status_code, (403, 404))
        self.assertTrue(ClassroomSchedule.objects.filter(pk=phys.pk).exists())

        # Mobile responsive rules present in teacher & student classroom templates
        t_tpl = (Path(settings.BASE_DIR) / "templates" / "portal" / "teacher" / "classroom_detail.html").read_text(encoding="utf-8")
        s_tpl = (Path(settings.BASE_DIR) / "templates" / "portal" / "student" / "classroom_detail.html").read_text(encoding="utf-8")
        self.assertIn("@media", t_tpl)
        self.assertIn("@media", s_tpl)
        self.assertIn("flex-wrap: wrap", s_tpl)


@override_settings(
    CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}},
)
class ClassroomAttendanceTests(TestCase):
    """Comprehensive tests for Classroom & Notes Attendance Management."""

    def setUp(self):
        from accounts.models import LibraryRuleSettings
        from .models import ClassroomSubject, ClassroomTeacherAssignment

        self.admin_user = User.objects.create_user("att_admin", password="!")
        self.library = Library.objects.create(
            user=self.admin_user,
            library_name="Alipurduar College Library",
            institute_name="Alipurduar College",
            institute_type="Institution",
            institute_email="att.college@example.test",
            address="College Para",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        LibraryRuleSettings.objects.update_or_create(library=self.library, defaults={"is_setup_complete": True})

        self.plan = Plan.objects.create(
            name="Institution Full Att Plan",
            slug="inst-att-pro",
            tier=Plan.TIER_PRO,
            price=Decimal("1499.00"),
            duration_days=30,
            is_active=True,
            is_draft=False,
            allow_student_portal=True,
            allow_teacher_portal=True,
            allow_advance_booking=True,
        )
        Subscription.objects.create(
            library=self.library,
            plan=self.plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today(),
            expiry_date=date.today() + timedelta(days=30),
        )

        self.teacher1 = Member.objects.create(
            owner=self.admin_user,
            member_id="DGACLTCH0001",
            role="teacher",
            first_name="Ananya",
            last_name="Roy",
            email="ananya.att@example.test",
            phone="9000003001",
            date_of_birth=date(1986, 5, 1),
            status="active",
        )
        self.teacher2 = Member.objects.create(
            owner=self.admin_user,
            member_id="DGACLTCH0002",
            role="teacher",
            first_name="Bikram",
            last_name="Sen",
            email="bikram.att@example.test",
            phone="9000003002",
            date_of_birth=date(1988, 6, 1),
            status="active",
        )
        self.student1 = Member.objects.create(
            owner=self.admin_user,
            member_id="DGACLSTU0001",
            role="student",
            roll_number="101",
            first_name="Ritwik",
            last_name="Das",
            email="ritwik.att@example.test",
            phone="9000004001",
            date_of_birth=date(2005, 3, 10),
            status="active",
        )
        self.student2 = Member.objects.create(
            owner=self.admin_user,
            member_id="DGACLSTU0002",
            role="student",
            roll_number="102",
            first_name="Moumita",
            last_name="Saha",
            email="moumita.att@example.test",
            phone="9000004002",
            date_of_birth=date(2005, 4, 10),
            status="active",
        )
        self.outsider_student = Member.objects.create(
            owner=self.admin_user,
            member_id="DGACLSTU0099",
            role="student",
            roll_number="199",
            first_name="Unenrolled",
            last_name="Student",
            email="outsider.att@example.test",
            phone="9000004099",
            date_of_birth=date(2005, 5, 10),
            status="active",
        )

        self.t1_user, self.t1_pw, _ = provision_portal_account(self.teacher1, library=self.library, send_email=False)
        self.t2_user, self.t2_pw, _ = provision_portal_account(self.teacher2, library=self.library, send_email=False)
        self.s1_user, self.s1_pw, _ = provision_portal_account(self.student1, library=self.library, send_email=False)
        self.s2_user, self.s2_pw, _ = provision_portal_account(self.student2, library=self.library, send_email=False)
        for u in (self.t1_user, self.t2_user, self.s1_user, self.s2_user):
            u.set_password("pw123")
            u.save()

        self.classroom = Classroom.objects.create(
            library=self.library,
            teacher=self.teacher1,
            name="B.Sc Semester 2",
            subject="Physics",
            section="Sec A",
        )
        self.phys_subj = ClassroomSubject.objects.create(
            library=self.library, classroom=self.classroom, name="Physics", code="PHY201"
        )
        self.chem_subj = ClassroomSubject.objects.create(
            library=self.library, classroom=self.classroom, name="Chemistry", code="CHM201"
        )
        ClassroomTeacherAssignment.objects.create(
            classroom=self.classroom, teacher=self.teacher1, subject=self.phys_subj, is_class_teacher=True
        )
        ClassroomTeacherAssignment.objects.create(
            classroom=self.classroom, teacher=self.teacher2, subject=self.chem_subj, is_class_teacher=False
        )
        ClassroomEnrollment.objects.create(classroom=self.classroom, student=self.student1)
        ClassroomEnrollment.objects.create(classroom=self.classroom, student=self.student2)

    def _login(self, user, password="pw123"):
        self.client.logout()
        self.assertTrue(self.client.login(username=user.username, password=password))

    def test_end_to_end_attendance_mark_edit_duplicate_prevention_student_sync_and_security(self):
        from pathlib import Path
        from django.conf import settings
        from .models import ClassroomAttendanceRecord, ClassroomAttendanceSession

        day1 = date.today() - timedelta(days=2)
        day2 = date.today() - timedelta(days=1)

        # 1. Zero records state on Student Portal before any attendance exists
        self._login(self.s1_user)
        stu_zero = self.client.get(
            reverse("portal:student_classroom_detail", args=[self.classroom.pk]) + "?tab=attendance"
        )
        self.assertEqual(stu_zero.status_code, 200)
        stu_zero_html = stu_zero.content.decode("utf-8")
        self.assertIn("No attendance recorded yet", stu_zero_html)
        self.assertIn("Unconducted, Cancelled, and Pending sessions are excluded", stu_zero_html)

        # 2. Student cannot POST to teacher attendance save route
        forbid_stu = self.client.post(
            reverse("portal:teacher_save_attendance", args=[self.classroom.pk]),
            {
                "attendance_date": day1.isoformat(),
                "subject": str(self.phys_subj.pk),
                f"status_{self.student1.pk}": "present",
            },
        )
        self.assertIn(forbid_stu.status_code, (403, 404))
        self.assertEqual(ClassroomAttendanceSession.objects.count(), 0)

        # 3. Teacher 1 (Class Teacher / Full Manager) marks attendance on day1 for Physics
        self._login(self.t1_user)
        resp_save = self.client.post(
            reverse("portal:teacher_save_attendance", args=[self.classroom.pk]),
            {
                "target_classroom_id": str(self.classroom.pk),
                "attendance_date": day1.isoformat(),
                "subject": str(self.phys_subj.pk),
                "academic_session": "2026–2027",
                "session_label": "Regular",
                "notes": "Morning lecture",
                f"status_{self.student1.pk}": "present",
                f"remarks_{self.student1.pk}": "On time",
                f"status_{self.student2.pk}": "absent",
                f"remarks_{self.student2.pk}": "Called sick",
            },
        )
        self.assertEqual(resp_save.status_code, 302)
        self.assertEqual(ClassroomAttendanceSession.objects.count(), 1)
        self.assertEqual(ClassroomAttendanceRecord.objects.count(), 2)
        sess1 = ClassroomAttendanceSession.objects.first()

        # 4. Duplicate prevention & Edit update: re-saving same classroom+date+subject updates records, zero duplicates!
        # Only Present and Absent are allowed (Late/Leave rejected).
        resp_invalid = self.client.post(
            reverse("portal:teacher_save_attendance", args=[self.classroom.pk]),
            {
                "target_classroom_id": str(self.classroom.pk),
                "attendance_date": day1.isoformat(),
                "subject": str(self.phys_subj.pk),
                f"status_{self.student1.pk}": "late",
            },
        )
        self.assertEqual(resp_invalid.status_code, 302)
        self.assertEqual(ClassroomAttendanceRecord.objects.get(session=sess1, student=self.student1).status, "present")

        resp_update = self.client.post(
            reverse("portal:teacher_save_attendance", args=[self.classroom.pk]),
            {
                "target_classroom_id": str(self.classroom.pk),
                "attendance_date": day1.isoformat(),
                "subject": str(self.phys_subj.pk),
                f"status_{self.student1.pk}": "present",
                f"remarks_{self.student1.pk}": "Attended lecture",
                f"status_{self.student2.pk}": "absent",
                f"remarks_{self.student2.pk}": "Unexcused absence",
            },
        )
        self.assertEqual(resp_update.status_code, 302)
        self.assertEqual(ClassroomAttendanceSession.objects.count(), 1)
        self.assertEqual(ClassroomAttendanceRecord.objects.count(), 2)
        rec1 = ClassroomAttendanceRecord.objects.get(session=sess1, student=self.student1)
        rec2 = ClassroomAttendanceRecord.objects.get(session=sess1, student=self.student2)
        self.assertEqual(rec1.status, "present")
        self.assertEqual(rec2.status, "absent")

        # 5. Unenrolled student injection must be rejected with 403
        forbid_unenrolled = self.client.post(
            reverse("portal:teacher_save_attendance", args=[self.classroom.pk]),
            {
                "attendance_date": day2.isoformat(),
                "subject": str(self.phys_subj.pk),
                f"status_{self.outsider_student.pk}": "present",
            },
        )
        self.assertEqual(forbid_unenrolled.status_code, 403)

        # 6. Teacher 2 (Chemistry subject-only teacher) cannot save or delete Physics attendance, CAN save Chemistry
        self._login(self.t2_user)
        forbid_subj = self.client.post(
            reverse("portal:teacher_save_attendance", args=[self.classroom.pk]),
            {
                "attendance_date": day2.isoformat(),
                "subject": str(self.phys_subj.pk),
                f"status_{self.student1.pk}": "present",
            },
        )
        self.assertEqual(forbid_subj.status_code, 403)

        forbid_del = self.client.post(reverse("portal:teacher_delete_attendance_session", args=[sess1.pk]))
        self.assertEqual(forbid_del.status_code, 403)

        ok_chem = self.client.post(
            reverse("portal:teacher_save_attendance", args=[self.classroom.pk]),
            {
                "attendance_date": day2.isoformat(),
                "subject": str(self.chem_subj.pk),
                "academic_session": "2026–2027",
                "session_label": "Regular",
                f"status_{self.student1.pk}": "present",
                f"status_{self.student2.pk}": "absent",
            },
        )
        self.assertEqual(ok_chem.status_code, 302)
        self.assertEqual(ClassroomAttendanceSession.objects.count(), 2)

        # 7. Teacher portal unified table, popup button, & student-wise history verification
        self._login(self.t1_user)
        t_view = self.client.get(
            reverse("portal:teacher_classroom_detail", args=[self.classroom.pk])
            + f"?att_subject={self.phys_subj.pk}&att_student={self.student1.pk}"
        )
        self.assertEqual(t_view.status_code, 200)
        t_html = t_view.content.decode("utf-8")
        self.assertIn("Today's Attendance", t_html)
        self.assertIn("Ritwik Das", t_html)
        self.assertIn("Topic: Morning lecture", t_html)
        self.assertLess(t_html.index("<strong>Physics</strong>"), t_html.index("Topic: Morning lecture"))
        self.assertIn("Attended lecture", t_html)
        self.assertIn("100.0%", t_html)
        self.assertIn('name="notes"', t_html)
        # All-students view renders session remarks right beside % in Summary column
        t_all_html = self.client.get(
            reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + "?tab=attendance"
        ).content.decode("utf-8")
        self.assertIn("tcd-att-summary-pct-row", t_all_html)
        self.assertIn("delete_confirm_modal.js", t_all_html)
        self.assertIn('data-dg-confirm-title="Delete Attendance Session"', t_all_html)
        self.assertNotIn("Delete this attendance session and all its entries?", t_all_html)
        self.assertIn('id="dcDeleteClassroomModal"', t_all_html)
        self.assertIn("js-open-delete-classroom", t_all_html)
        self.assertIn('id="tcdOpenSubjAttReportBtn"', t_all_html)
        self.assertIn('id="tcdSubjAttReportModal"', t_all_html)
        self.assertIn('id="tcdSubjAttReportTable"', t_all_html)
        subj_modal_html = t_all_html.split('id="tcdSubjAttReportModal"', 1)[1].split('id="tcdStuEligibilityModal"', 1)[0]
        self.assertIn("Ritwik Das", subj_modal_html)
        self.assertIn("Moumita Saha", subj_modal_html)
        self.assertIn("Physics", subj_modal_html)
        self.assertIn('id="tcdOpenStuEligibilityBtn"', t_all_html)
        self.assertIn('id="tcdStuEligibilityModal"', t_all_html)
        self.assertIn("Unexcused absence", t_all_html)
        self.assertIn("Attended lecture", t_all_html)
        # Only ONE unified table exists inside the attendance section (popup holds marking grid)
        sec_part = t_html.split('id="tcdAttendanceSection"', 1)[1].split('id="tcdAttModal"', 1)[0]
        self.assertEqual(sec_part.count("<table"), 1)
        self.assertNotIn('id="tcdAttModal" class="tcd-att-modal-backdrop is-open"', t_html)

        # Clicking Edit (?att_session=...) auto-opens the Attendance Modal Popup
        t_edit_popup = self.client.get(
            reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + f"?tab=attendance&att_session={sess1.pk}"
        ).content.decode("utf-8")
        self.assertIn('class="tcd-att-modal-backdrop is-open"', t_edit_popup)

        # 8. Student 1 & Student 2 isolation + exact calculation check
        # Student 1: 1 Present (Physics) + 1 Present (Chemistry) -> 2/2 = 100.0%
        self._login(self.s1_user)
        s1_page = self.client.get(
            reverse("portal:student_classroom_detail", args=[self.classroom.pk]) + "?tab=attendance"
        )
        self.assertEqual(s1_page.status_code, 200)
        s1_html = s1_page.content.decode("utf-8")
        self.assertIn("Attendance: 100.0%", s1_html)
        self.assertIn("Topic: Morning lecture", s1_html)
        self.assertLess(s1_html.index("<strong>Physics</strong>"), s1_html.index("Topic: Morning lecture"))
        self.assertIn("Attended lecture", s1_html)
        self.assertNotIn("Unexcused absence", s1_html)
        self.assertNotIn("Moumita Saha", s1_html)

        # Student 2: 1 Absent (Physics) + 1 Absent (Chemistry) -> 0/2 = 0.0%
        self._login(self.s2_user)
        s2_page = self.client.get(
            reverse("portal:student_classroom_detail", args=[self.classroom.pk]) + "?tab=attendance"
        )
        self.assertEqual(s2_page.status_code, 200)
        s2_html = s2_page.content.decode("utf-8")
        self.assertIn("Attendance: 0.0%", s2_html)
        self.assertIn("Unexcused absence", s2_html)
        self.assertNotIn("Attended lecture", s2_html)

        # 9. Cross-library tenant isolation
        other_user = User.objects.create_user("att_other_admin", password="!")
        other_lib = Library.objects.create(
            user=other_user,
            library_name="Other Inst Lib",
            institute_name="Other Inst",
            institute_type="Institution",
            institute_email="other.att@example.test",
            address="Road 9",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        from accounts.models import LibraryRuleSettings as _LRS
        _LRS.objects.update_or_create(library=other_lib, defaults={"is_setup_complete": True})
        self._login(other_user, "!")
        cross_del = self.client.post(reverse("portal:teacher_delete_attendance_session", args=[sess1.pk]))
        self.assertIn(cross_del.status_code, (403, 404))
        self.assertTrue(ClassroomAttendanceSession.objects.filter(pk=sess1.pk).exists())

        # 10. Mobile & template structural checks
        t_tpl = (Path(settings.BASE_DIR) / "templates" / "portal" / "teacher" / "classroom_detail.html").read_text(encoding="utf-8")
        s_tpl = (Path(settings.BASE_DIR) / "templates" / "portal" / "student" / "classroom_detail.html").read_text(encoding="utf-8")
        self.assertIn(".tcd-att-pills", t_tpl)
        self.assertIn("tcdMarkAllPresentBtn", t_tpl)
        self.assertIn("?tab=attendance", s_tpl)
        self.assertIn("Subject-wise Summary", s_tpl)

    def test_student_portal_modern_tabs_calendar_notice_pdf_preview_and_discussion_dropzone(self):
        from .models import ClassroomAnnouncement, ClassroomQuestion, ClassroomSchedule

        today = date.today()
        sched = ClassroomSchedule.objects.create(
            library=self.library,
            classroom=self.classroom,
            subject=self.phys_subj,
            subject_name=self.phys_subj.name,
            teacher=self.teacher1,
            class_mode=ClassroomSchedule.MODE_ONLINE,
            class_date=today,
            start_time=timezone.datetime.strptime("10:00", "%H:%M").time(),
            end_time=timezone.datetime.strptime("11:00", "%H:%M").time(),
            meeting_platform="google_meet",
            meeting_title="Modern Wave Optics",
            meeting_link="https://meet.google.com/abc-defg-hij",
        )
        ann_pdf = ClassroomAnnouncement.objects.create(
            classroom=self.classroom,
            author=self.teacher1,
            title="Exam Timetable Notice",
            message="Please check the attached timetable PDF.",
            status=ClassroomAnnouncement.STATUS_PUBLISHED,
            is_pinned=True,
            attachment_data=b"%PDF-1.4 sample notice pdf bytes",
            attachment_name="exam_timetable.pdf",
            attachment_mime="application/pdf",
            attachment_size=32,
        )
        ann_img = ClassroomAnnouncement.objects.create(
            classroom=self.classroom,
            author=self.teacher1,
            title="Lab Map Poster",
            message="Updated laboratory room diagram.",
            status=ClassroomAnnouncement.STATUS_PUBLISHED,
            attachment_data=b"\x89PNG\r\n\x1a\nfake",
            attachment_name="lab_map.png",
            attachment_mime="image/png",
            attachment_size=12,
        )
        StudyMaterial.objects.create(
            classroom=self.classroom,
            teacher=self.teacher1,
            subject=self.phys_subj,
            title="Assignment 1: Optics",
            material_type=StudyMaterial.TYPE_ASSIGNMENT,
            description="Solve all 5 questions.",
        )

        # Enrolled student checks all modernized tabs
        self._login(self.s1_user)

        # Schedule tab has interactive Monthly Calendar + today's class chip
        sched_resp = self.client.get(
            reverse("portal:student_classroom_detail", args=[self.classroom.pk])
            + f"?tab=schedule&sdate={today.isoformat()}"
        )
        self.assertEqual(sched_resp.status_code, 200)
        sched_html = sched_resp.content.decode("utf-8")
        self.assertIn("scd-workspace", sched_html)
        self.assertIn('id="scdWorkspaceNavStyles"', sched_html)
        self.assertIn('id="scdNavCard"', sched_html)
        self.assertIn('id="scdMobileNavToggle"', sched_html)
        scd_nav_css = sched_html.split('id="scdWorkspaceNavStyles"', 1)[1].split("</style>", 1)[0]
        self.assertNotIn("overflow-x: auto;", scd_nav_css)
        self.assertIn("scd-cal-grid", sched_html)
        self.assertIn(today.strftime("%B %Y"), sched_html)
        self.assertIn("Modern Wave Optics", sched_html)

        # Announcements tab shows inline PDF partial preview + View/Download + Image preview
        ann_resp = self.client.get(
            reverse("portal:student_classroom_detail", args=[self.classroom.pk]) + "?tab=announcements"
        )
        self.assertEqual(ann_resp.status_code, 200)
        ann_html = ann_resp.content.decode("utf-8")
        self.assertIn("scd-notice-preview__frame", ann_html)
        self.assertIn("View Full PDF", ann_html)
        self.assertIn("Download Notice PDF", ann_html)
        self.assertIn("scd-notice-preview__img", ann_html)
        self.assertIn("View Image", ann_html)

        # Inline preview endpoint serves inline PDF/Image with SAMEORIGIN, default downloads as attachment
        pdf_inline = self.client.get(
            reverse("portal:student_download_announcement_attachment", args=[ann_pdf.pk]) + "?disposition=inline"
        )
        self.assertEqual(pdf_inline.status_code, 200)
        self.assertEqual(pdf_inline["Content-Type"], "application/pdf")
        self.assertIn("inline;", pdf_inline["Content-Disposition"])
        self.assertEqual(pdf_inline["X-Frame-Options"], "SAMEORIGIN")

        img_inline = self.client.get(
            reverse("portal:student_download_announcement_attachment", args=[ann_img.pk]) + "?disposition=inline"
        )
        self.assertEqual(img_inline.status_code, 200)
        self.assertEqual(img_inline["Content-Type"], "image/png")

        pdf_dl = self.client.get(
            reverse("portal:student_download_announcement_attachment", args=[ann_pdf.pk])
        )
        self.assertEqual(pdf_dl.status_code, 200)
        self.assertIn("attachment;", pdf_dl["Content-Disposition"])

        # Discussions tab renders modern dropzone and displays file_data attachments properly
        q_upload = SimpleUploadedFile("doubt.pdf", b"%PDF-1.4 doubt bytes", content_type="application/pdf")
        self.client.post(
            reverse("portal:student_ask_question", args=[self.classroom.pk]),
            {
                "title": "Question on Lens Formula",
                "subject": str(self.phys_subj.pk),
                "question_text": "Need help with sign convention.",
                "attachment_file": q_upload,
            },
        )
        disc_resp = self.client.get(
            reverse("portal:student_classroom_detail", args=[self.classroom.pk]) + "?tab=discussions"
        )
        self.assertEqual(disc_resp.status_code, 200)
        disc_html = disc_resp.content.decode("utf-8")
        self.assertIn("scd-dropzone", disc_html)
        self.assertIn("doubt.pdf", disc_html)
        q_obj = ClassroomQuestion.objects.get(title="Question on Lens Formula")
        q_inline = self.client.get(
            reverse("portal:student_download_discussion_attachment", args=[q_obj.pk]) + "?disposition=inline"
        )
        self.assertEqual(q_inline.status_code, 200)
        self.assertEqual(q_inline["Content-Type"], "application/pdf")

        # Assignments tab stacks optional note and Submit button cleanly below dropzone
        assign_html = self.client.get(
            reverse("portal:student_classroom_detail", args=[self.classroom.pk]) + "?tab=assignments"
        ).content.decode("utf-8")
        self.assertIn("scd-assign-submit-box", assign_html)
        self.assertIn("scd-assign-btn-row", assign_html)

        # Classmates tab renders modern card directory
        mates_html = self.client.get(
            reverse("portal:student_classroom_detail", args=[self.classroom.pk]) + "?tab=classmates"
        ).content.decode("utf-8")
        self.assertIn("scd-mate-grid", mates_html)
        self.assertIn("scd-mate-card", mates_html)
        self.assertIn("Moumita Saha", mates_html)

        # Unenrolled outsider cannot access inline announcement attachment
        out_user, _, _ = provision_portal_account(self.outsider_student, library=self.library, send_email=False)
        out_user.set_password("pw123")
        out_user.save()
        self._login(out_user)
        forbid_att = self.client.get(
            reverse("portal:student_download_announcement_attachment", args=[ann_pdf.pk]) + "?disposition=inline"
        )
        self.assertEqual(forbid_att.status_code, 403)
        self.assertTrue(ClassroomSchedule.objects.filter(pk=sched.pk).exists())

        # Teacher classroom list renders per-page quick buttons matching Student Classroom structure + New Classroom popup modal
        self._login(self.t1_user)
        t_list_html = self.client.get(reverse("portal:teacher_classrooms")).content.decode("utf-8")
        sidebar_html = t_list_html.split('<nav class="portal-nav">', 1)[1].split("</nav>", 1)[0]
        self.assertIn("My Classrooms", sidebar_html)
        self.assertNotIn("Create Classroom", sidebar_html)
        self.assertIn("tc-actions", t_list_html)
        create_form_html = t_list_html.split('id="tcCreateClassroomForm"', 1)[1].split("</form>", 1)[0]
        self.assertIn('name="name"', create_form_html)
        self.assertIn('name="section"', create_form_html)
        self.assertIn('name="description"', create_form_html)
        self.assertNotIn('name="subject"', create_form_html)
        self.assertIn("tc-quick-menu", t_list_html)
        self.assertIn('id="tcOpenCreateClassroomBtn"', t_list_html)
        self.assertIn('id="tcCreateClassroomModal"', t_list_html)
        self.assertIn('id="tcCreateClassroomForm"', t_list_html)
        for tab_name in ("overview", "materials", "students", "attendance", "schedule", "submissions", "announcements", "discussions", "results", "access", "faculty"):
            self.assertIn(f"?tab={tab_name}", t_list_html)

        self._login(self.s1_user)
        s_list_html = self.client.get(reverse("portal:student_classrooms")).content.decode("utf-8")
        self.assertIn("sc-quick-menu", s_list_html)
        self._login(self.t1_user)

        # Teacher classroom detail shows ONE page per tab (Overview does NOT dump Study Materials / Results / Attendance inline)
        t_ov_html = self.client.get(reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + "?tab=overview").content.decode("utf-8")
        self.assertIn("Classroom Overview", t_ov_html)
        self.assertIn("tcd-workspace", t_ov_html)
        self.assertIn('id="tcdWorkspaceNavStyles"', t_ov_html)
        self.assertIn("tcd-nav-bar", t_ov_html)
        self.assertIn('id="tcdMobileNavToggle"', t_ov_html)
        self.assertNotIn("scrollbar-width: thin;", t_ov_html.split("</style>")[0])
        self.assertNotIn('id="tcdAttendanceForm"', t_ov_html)
        self.assertNotIn('id="tcdScheduleForm"', t_ov_html)
        self.assertNotIn('id="tcdAccessForm"', t_ov_html)

        t_mat_html = self.client.get(reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + "?tab=materials").content.decode("utf-8")
        self.assertIn('id="tcdUploadForm"', t_mat_html)
        self.assertIn('id="tcdOpenUploadMatBtn"', t_mat_html)
        self.assertIn('id="tcdUploadMatModal"', t_mat_html)
        self.assertLess(t_mat_html.index('id="uploadedMatListTitle"'), t_mat_html.index('id="tcdUploadMatModal"'))
        self.assertNotIn('id="tcdAttendanceForm"', t_mat_html)

        t_stu_html = self.client.get(reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + "?tab=students").content.decode("utf-8")
        self.assertIn('id="enrolledStudentsTitle"', t_stu_html)
        self.assertIn('id="tcdOpenAddStudentsBtn"', t_stu_html)
        self.assertIn("Add Students to the Class", t_stu_html)
        self.assertIn('id="tcdAddStudentsModal"', t_stu_html)
        self.assertIn('id="tcdEnrollStudentsForm"', t_stu_html)
        self.assertLess(t_stu_html.index('id="enrolledStudentsTitle"'), t_stu_html.index('id="tcdAddStudentsModal"'))

        # Teacher schedule tab renders interactive calendar first and minimal schedule modal popup
        t_sched_html = self.client.get(reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + "?tab=schedule").content.decode("utf-8")
        self.assertIn('id="tcdScheduleCalendar"', t_sched_html)
        self.assertIn("js-tcd-cal-day", t_sched_html)
        self.assertIn('id="tcdScheduleModal"', t_sched_html)
        self.assertIn('id="tcdScheduleForm"', t_sched_html)
        self.assertLess(t_sched_html.index('id="tcdScheduleCalendar"'), t_sched_html.index('id="tcdScheduleModal"'))

        # Minimal Physical schedule submit without heavy location/building/floor succeeds cleanly with Room Number & Instructions
        min_date = today + timedelta(days=5)
        min_phys_resp = self.client.post(
            reverse("portal:teacher_save_schedule", args=[self.classroom.pk]),
            {
                "subject": str(self.phys_subj.pk),
                "teacher": str(self.teacher1.pk),
                "class_mode": "physical",
                "class_date": min_date.isoformat(),
                "start_time": "15:00",
                "end_time": "16:00",
                "room_number": "Lab-108",
                "instructions": "Bring lab notebook",
            },
        )
        self.assertEqual(min_phys_resp.status_code, 302)
        min_sched = ClassroomSchedule.objects.get(classroom=self.classroom, class_date=min_date, room_number="Lab-108")
        self.assertEqual(min_sched.instructions, "Bring lab notebook")
        self.assertTrue(bool(min_sched.location))

        # Minimal Online schedule submit without meeting_title defaults cleanly
        min_online_resp = self.client.post(
            reverse("portal:teacher_save_schedule", args=[self.classroom.pk]),
            {
                "subject": str(self.phys_subj.pk),
                "teacher": str(self.teacher1.pk),
                "class_mode": "online",
                "class_date": min_date.isoformat(),
                "start_time": "16:30",
                "end_time": "17:30",
                "meeting_link": "https://meet.google.com/min-live-cls",
                "instructions": "Keep mic muted on join",
            },
        )
        self.assertEqual(min_online_resp.status_code, 302)
        min_online = ClassroomSchedule.objects.get(classroom=self.classroom, class_date=min_date, class_mode="online")
        self.assertEqual(min_online.meeting_platform, ClassroomSchedule.PLATFORM_GMEET)
        self.assertEqual(min_online.instructions, "Keep mic muted on join")
        self.assertTrue(bool(min_online.meeting_title))

        # Faculty & Subjects tab renders modern subject cards, assignment list table, and popup modal triggers
        t_fac_ro_html = self.client.get(reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + "?tab=faculty").content.decode("utf-8")
        self.assertIn("tcd-subj-grid", t_fac_ro_html)
        self.assertIn('id="tcdFacultyListTable"', t_fac_ro_html)

        self.client.logout()
        self.client.force_login(self.admin_user)
        t_fac_html = self.client.get(reverse("portal:admin_classroom_detail", args=[self.classroom.pk]) + "?tab=faculty").content.decode("utf-8")
        self.assertIn("tcd-subj-grid", t_fac_html)
        self.assertIn('id="tcdFacultyListTable"', t_fac_html)
        self.assertIn('id="tcdOpenAddSubjectBtn"', t_fac_html)
        self.assertIn('id="tcdAddSubjectModal"', t_fac_html)
        self.assertIn('id="tcdAddSubjectForm"', t_fac_html)
        self.assertIn('id="tcdOpenAssignTeacherBtn"', t_fac_html)
        self.assertIn("Teacher Assign to Subject", t_fac_html)
        self.assertIn('id="tcdAssignTeacherModal"', t_fac_html)
        self.assertIn('id="tcdAssignTeacherForm"', t_fac_html)
        self.assertLess(t_fac_html.index('id="tcdFacultyListTable"'), t_fac_html.index('id="tcdAssignTeacherModal"'))
        self.assertLess(t_fac_html.index('id="tcdFacultyAssignPanel"'), t_fac_html.index('id="tcdSubjectsPanel"'))

        # Results tab renders assessments list table at top and Create Result popup modal
        self._login(self.t1_user)
        t_res_html = self.client.get(reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + "?tab=results").content.decode("utf-8")
        self.assertIn('id="tcdResultsListTable"', t_res_html)
        self.assertIn('id="tcdOpenCreateResultBtn"', t_res_html)
        self.assertIn("Create Result", t_res_html)
        self.assertIn('id="tcdCreateResultModal"', t_res_html)
        self.assertIn('id="tcdCreateResultForm"', t_res_html)
        self.assertLess(t_res_html.index('id="tcdResultsListTable"'), t_res_html.index('id="tcdCreateResultModal"'))

    def test_teacher_only_otp_classroom_deletion(self):
        import re
        from django.core import mail
        from portal.models import Classroom

        # 1. Owning teacher sees Delete Classroom button & OTP modal; Admin & non-owner Teacher do NOT
        self._login(self.t1_user)
        t1_list = self.client.get(reverse("portal:teacher_classrooms")).content.decode("utf-8")
        self.assertIn("js-open-delete-classroom", t1_list)
        self.assertIn('id="dcDeleteClassroomModal"', t1_list)
        t1_detail = self.client.get(reverse("portal:teacher_classroom_detail", args=[self.classroom.pk])).content.decode("utf-8")
        self.assertIn('id="tcdDeleteClassroomBtn"', t1_detail)
        self.assertIn('id="dcDeleteClassroomModal"', t1_detail)

        self._login(self.t2_user)
        t2_detail = self.client.get(reverse("portal:teacher_classroom_detail", args=[self.classroom.pk])).content.decode("utf-8")
        self.assertNotIn('id="tcdDeleteClassroomBtn"', t2_detail)

        self.client.logout()
        self.client.force_login(self.admin_user)
        adm_detail = self.client.get(reverse("portal:admin_classroom_detail", args=[self.classroom.pk])).content.decode("utf-8")
        self.assertNotIn('id="tcdDeleteClassroomBtn"', adm_detail)
        self.assertNotIn('id="dcDeleteClassroomModal"', adm_detail)

        # 2. Admin, Student, and non-owner Subject Teacher are forbidden (403) from sending OTP or deleting
        send_url = reverse("portal:teacher_classroom_delete_send_otp", args=[self.classroom.pk])
        confirm_url = reverse("portal:teacher_classroom_delete_confirm", args=[self.classroom.pk])
        for actor_fn in (
            lambda: self.client.force_login(self.admin_user),
            lambda: self._login(self.s1_user),
            lambda: self._login(self.t2_user),
        ):
            self.client.logout()
            actor_fn()
            self.assertEqual(self.client.post(send_url).status_code, 403)
            self.assertEqual(self.client.post(confirm_url, {"otp_code": "123456"}).status_code, 403)
            self.assertTrue(Classroom.objects.filter(pk=self.classroom.pk).exists())

        # 3. Owning Teacher confirms -> receives OTP in email -> wrong OTP fails, valid OTP deletes classroom
        mail.outbox.clear()
        self._login(self.t1_user)
        send_resp = self.client.post(send_url)
        self.assertEqual(send_resp.status_code, 200)
        send_json = send_resp.json()
        self.assertTrue(send_json["success"])
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.teacher1.email])
        self.assertIn("Classroom Deletion", mail.outbox[0].subject)

        match = re.search(r"\b(\d{6})\b", mail.outbox[0].subject)
        self.assertIsNotNone(match)
        otp_code = match.group(1)

        bad_resp = self.client.post(confirm_url, {"otp_code": "000000"})
        self.assertEqual(bad_resp.status_code, 400)
        self.assertFalse(bad_resp.json()["success"])
        self.assertTrue(Classroom.objects.filter(pk=self.classroom.pk).exists())

        ok_resp = self.client.post(confirm_url, {"otp_code": otp_code})
        self.assertEqual(ok_resp.status_code, 200)
        ok_json = ok_resp.json()
        self.assertTrue(ok_json["success"])
        self.assertEqual(ok_json["redirect_url"], reverse("portal:teacher_classrooms"))
        self.assertFalse(Classroom.objects.filter(pk=self.classroom.pk).exists())


class MultiTeacherCollaborationTests(TestCase):
    """Comprehensive tests for multi-teacher classroom assignment, permissions, isolation, and shared data."""

    def setUp(self):
        from accounts.models import LibraryRuleSettings
        from subscriptions.models import Plan, Subscription

        self.admin_a = User.objects.create_user(username="adm_mt_a", password="!", email="adm_mta@example.test")
        self.lib_a = Library.objects.create(
            user=self.admin_a,
            library_name="Inst A Library",
            institute_name="Inst A College",
            institute_type="Institution",
            institute_email="inst_a@example.test",
            address="Main Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.admin_b = User.objects.create_user(username="adm_mt_b", password="!", email="adm_mtb@example.test")
        self.lib_b = Library.objects.create(
            user=self.admin_b,
            library_name="Inst B Library",
            institute_name="Inst B College",
            institute_type="Institution",
            institute_email="inst_b@example.test",
            address="Hill Cart Road",
            district="Darjeeling",
            state="WB",
            country="India",
        )
        for lib in (self.lib_a, self.lib_b):
            LibraryRuleSettings.objects.update_or_create(library=lib, defaults={"is_setup_complete": True})
        plan = Plan.objects.create(
            name="Inst Pro CoTeach",
            slug="inst-pro-coteach",
            tier=Plan.TIER_PRO,
            price=Decimal("999.00"),
            duration_days=30,
            is_active=True,
            is_draft=False,
            allow_student_portal=True,
            allow_teacher_portal=True,
        )
        for lib in (self.lib_a, self.lib_b):
            Subscription.objects.create(
                library=lib,
                plan=plan,
                status=Subscription.STATUS_ACTIVE,
                start_date=date.today(),
                expiry_date=date.today() + timedelta(days=30),
            )

        self.creator = Member.objects.create(
            owner=self.admin_a,
            member_id="DGMTTCH001",
            role="teacher",
            first_name="Suman",
            last_name="Chakraborty",
            email="suman.creator@example.test",
            phone="9100000001",
            date_of_birth=date(1985, 1, 10),
            specialization="Computer Science",
            status="active",
        )
        self.co_teacher_1 = Member.objects.create(
            owner=self.admin_a,
            member_id="DGMTTCH002",
            role="teacher",
            first_name="Priya",
            last_name="Nandi",
            email="priya.coteach@example.test",
            phone="9100000002",
            date_of_birth=date(1989, 2, 12),
            specialization="Algorithms",
            status="active",
        )
        self.co_teacher_2 = Member.objects.create(
            owner=self.admin_a,
            member_id="DGMTTCH003",
            role="teacher",
            first_name="Rohan",
            last_name="Saha",
            email="rohan.coteach@example.test",
            phone="9100000003",
            date_of_birth=date(1990, 3, 15),
            specialization="Databases",
            status="active",
        )
        self.inactive_teacher = Member.objects.create(
            owner=self.admin_a,
            member_id="DGMTTCH004",
            role="teacher",
            first_name="Inactive",
            last_name="Teacher",
            email="inactive.tch@example.test",
            phone="9100000004",
            date_of_birth=date(1987, 4, 20),
            status="inactive",
        )
        self.other_inst_teacher = Member.objects.create(
            owner=self.admin_b,
            member_id="DGB_TCH001",
            role="teacher",
            first_name="Foreign",
            last_name="Teacher",
            email="foreign@example.test",
            phone="9100000005",
            date_of_birth=date(1986, 5, 22),
            status="active",
        )
        self.student_1 = Member.objects.create(
            owner=self.admin_a,
            member_id="DGMTSTU001",
            role="student",
            roll_number="101",
            first_name="Arjun",
            last_name="Das",
            email="arjun.stu@example.test",
            phone="9100000010",
            date_of_birth=date(2005, 6, 1),
            status="active",
        )

        self.creator_user, _, _ = provision_portal_account(self.creator, library=self.lib_a, send_email=False)
        self.co1_user, _, _ = provision_portal_account(self.co_teacher_1, library=self.lib_a, send_email=False)
        self.co2_user, _, _ = provision_portal_account(self.co_teacher_2, library=self.lib_a, send_email=False)
        self.foreign_user, _, _ = provision_portal_account(self.other_inst_teacher, library=self.lib_b, send_email=False)
        for u in (self.creator_user, self.co1_user, self.co2_user, self.foreign_user):
            u.set_password("pw123")
            u.save()

    def _login(self, user):
        self.client.logout()
        self.assertTrue(self.client.login(username=user.username, password="pw123"))

    def test_creator_assigns_multiple_teachers_shared_data_strict_permissions_and_removal(self):
        import json
        from django.core.files.uploadedfile import SimpleUploadedFile
        from portal.models import (
            Classroom,
            ClassroomAttendanceSession,
            ClassroomEnrollment,
            ClassroomTeacherAssignment,
            PortalNotification,
            StudyMaterial,
        )

        # 1. Creator creates classroom via standard teacher_classroom_create flow (without subject field)
        self._login(self.creator_user)
        c_form_page = self.client.get(reverse("portal:teacher_classroom_create")).content.decode("utf-8")
        self.assertIn('name="name"', c_form_page)
        self.assertIn('name="section"', c_form_page)
        self.assertIn('name="description"', c_form_page)
        self.assertNotIn('name="subject"', c_form_page)
        c_resp = self.client.post(
            reverse("portal:teacher_classroom_create"),
            {"name": "CS Sem 4", "section": "A", "description": "Core CS"},
        )
        self.assertEqual(c_resp.status_code, 302)
        classroom = Classroom.objects.get(library=self.lib_a, name="CS Sem 4")
        self.assertEqual(classroom.subject, "")
        self.assertEqual(classroom.teacher_id, self.creator.pk)

        # 2. Available teachers API lists ONLY same-institution active non-creator unassigned teachers
        avail_url = reverse("portal:teacher_available_teachers_api", args=[classroom.pk])
        avail_resp = self.client.get(avail_url)
        self.assertEqual(avail_resp.status_code, 200)
        avail_ids = {row["id"] for row in avail_resp.json()["teachers"]}
        self.assertEqual(avail_ids, {self.co_teacher_1.pk, self.co_teacher_2.pk})
        self.assertNotIn(self.creator.pk, avail_ids)
        self.assertNotIn(self.inactive_teacher.pk, avail_ids)
        self.assertNotIn(self.other_inst_teacher.pk, avail_ids)

        # Search query filters cleanly
        search_resp = self.client.get(avail_url + "?q=Priya")
        self.assertEqual([r["id"] for r in search_resp.json()["teachers"]], [self.co_teacher_1.pk])

        # 3. Cross-institution teacher assignment is blocked
        add_url = reverse("portal:teacher_assign_teachers", args=[classroom.pk])
        foreign_try = self.client.post(
            add_url,
            data=json.dumps({"teacher_ids": [self.other_inst_teacher.pk]}),
            content_type="application/json",
        )
        self.assertEqual(foreign_try.status_code, 400)
        self.assertFalse(ClassroomTeacherAssignment.objects.filter(classroom=classroom, teacher=self.other_inst_teacher).exists())

        # 4. Creator bulk-assigns co_teacher_1 & co_teacher_2 together
        bulk_resp = self.client.post(
            add_url,
            data=json.dumps({"teacher_ids": [self.co_teacher_1.pk, self.co_teacher_2.pk]}),
            content_type="application/json",
        )
        self.assertEqual(bulk_resp.status_code, 200)
        self.assertEqual(bulk_resp.json()["added_count"], 2)
        self.assertTrue(PortalNotification.objects.filter(member=self.co_teacher_1, library=self.lib_a).exists())

        # Duplicate assignment prevented in API & POST
        self.assertEqual(self.client.get(avail_url).json()["teachers"], [])
        dup_resp = self.client.post(
            add_url,
            data=json.dumps({"teacher_ids": [self.co_teacher_1.pk]}),
            content_type="application/json",
        )
        self.assertEqual(dup_resp.status_code, 400)

        # Creator still retains full management & global-theme CSS vars used cleanly
        creator_fac_html = self.client.get(reverse("portal:teacher_classroom_detail", args=[classroom.pk]) + "?tab=faculty").content.decode("utf-8")
        self.assertIn('id="tcdTeachersSection"', creator_fac_html)
        self.assertIn('id="tcdOpenAddTeachersBtn"', creator_fac_html)
        self.assertIn("Priya Nandi", creator_fac_html)
        self.assertIn("Rohan Saha", creator_fac_html)
        self.assertIn("js-tcd-remove-teacher", creator_fac_html)

        # 5. Assigned Teacher sees classroom in My Classrooms, sees Creator + co-teachers, CANNOT assign or remove teachers
        self._login(self.co1_user)
        co1_list = self.client.get(reverse("portal:teacher_classrooms")).content.decode("utf-8")
        self.assertIn("CS Sem 4", co1_list)
        self.assertIn("Assigned Teacher", co1_list)

        co1_fac = self.client.get(reverse("portal:teacher_classroom_detail", args=[classroom.pk]) + "?tab=faculty").content.decode("utf-8")
        self.assertIn("Suman Chakraborty", co1_fac)
        self.assertIn("Priya Nandi", co1_fac)
        self.assertNotIn('id="tcdOpenAddTeachersBtn"', co1_fac)
        self.assertNotIn('id="tcdAddTeachersModal"', co1_fac)
        self.assertNotIn("js-tcd-remove-teacher", co1_fac)
        self.assertNotIn('id="tcdOpenAssignTeacherBtn"', co1_fac)

        # Direct URL / API bypass attempts by Assigned Teacher MUST return 403 Forbidden
        self.assertEqual(self.client.get(avail_url).status_code, 403)
        self.assertEqual(
            self.client.post(add_url, data=json.dumps({"teacher_ids": [self.co_teacher_2.pk]}), content_type="application/json").status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse("portal:teacher_assign_teacher", args=[classroom.pk]), {"teacher_id": str(self.co_teacher_2.pk), "is_class_teacher": "1"}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse("portal:teacher_remove_co_teacher", args=[classroom.pk, self.co_teacher_2.pk])).status_code,
            403,
        )
        co2_assign = ClassroomTeacherAssignment.objects.get(classroom=classroom, teacher=self.co_teacher_2)
        self.assertEqual(
            self.client.post(reverse("portal:teacher_remove_teacher_assignment", args=[classroom.pk, co2_assign.pk])).status_code,
            403,
        )

        # 6. Assigned Teacher operates shared classroom features (Enroll Student + Upload Material + Attendance)
        enroll_resp = self.client.post(
            reverse("portal:teacher_enroll_students", args=[classroom.pk]),
            {"student_ids": [str(self.student_1.pk)]},
        )
        self.assertEqual(enroll_resp.status_code, 302)
        self.assertTrue(ClassroomEnrollment.objects.filter(classroom=classroom, student=self.student_1).exists())

        note_file = SimpleUploadedFile("shared_note.pdf", b"%PDF-1.4 shared", content_type="application/pdf")
        mat_resp = self.client.post(
            reverse("portal:teacher_upload_material", args=[classroom.pk]),
            {"title": "Graph Traversal Notes", "material_type": "note", "upload_file": note_file},
        )
        self.assertEqual(mat_resp.status_code, 302)
        mat_obj = StudyMaterial.objects.get(classroom=classroom, title="Graph Traversal Notes")
        self.assertEqual(mat_obj.teacher_id, self.co_teacher_1.pk)

        att_resp = self.client.post(
            reverse("portal:teacher_save_attendance", args=[classroom.pk]),
            {
                "attendance_date": date.today().isoformat(),
                f"status_{self.student_1.pk}": "present",
            },
        )
        self.assertEqual(att_resp.status_code, 302)
        att_sess = ClassroomAttendanceSession.objects.get(classroom=classroom, attendance_date=date.today())
        self.assertEqual(att_sess.taken_by_id, self.co_teacher_1.pk)

        # Creator & co_teacher_2 see shared data & activity attribution immediately
        self._login(self.creator_user)
        mat_html = self.client.get(reverse("portal:teacher_classroom_detail", args=[classroom.pk]) + "?tab=materials").content.decode("utf-8")
        self.assertIn("Graph Traversal Notes", mat_html)
        self.assertIn("Priya Nandi", mat_html)
        att_html = self.client.get(reverse("portal:teacher_classroom_detail", args=[classroom.pk]) + "?tab=attendance").content.decode("utf-8")
        self.assertIn("Priya Nandi", att_html)

        # 7. Foreign-institution teacher is completely isolated
        self._login(self.foreign_user)
        self.assertEqual(self.client.get(reverse("portal:teacher_classroom_detail", args=[classroom.pk])).status_code, 404)
        self.assertEqual(self.client.get(avail_url).status_code, 403)

        # 8. Creator removes co_teacher_1 -> co_teacher_1 loses access, co_teacher_2 & student data & past activity stay intact, creator can re-assign later
        self._login(self.creator_user)
        rm_resp = self.client.post(reverse("portal:teacher_remove_co_teacher", args=[classroom.pk, self.co_teacher_1.pk]))
        self.assertEqual(rm_resp.status_code, 302)
        self.assertFalse(ClassroomTeacherAssignment.objects.filter(classroom=classroom, teacher=self.co_teacher_1).exists())
        self.assertTrue(ClassroomEnrollment.objects.filter(classroom=classroom, student=self.student_1).exists())
        self.assertTrue(StudyMaterial.objects.filter(pk=mat_obj.pk).exists())
        self.assertTrue(ClassroomAttendanceSession.objects.filter(pk=att_sess.pk).exists())
        self.assertTrue(ClassroomTeacherAssignment.objects.filter(classroom=classroom, teacher=self.co_teacher_2).exists())

        # Removed teacher can no longer view classroom
        self._login(self.co1_user)
        self.assertEqual(self.client.get(reverse("portal:teacher_classroom_detail", args=[classroom.pk])).status_code, 404)
        co1_list_after = self.client.get(reverse("portal:teacher_classrooms")).content.decode("utf-8")
        self.assertIn("All Classrooms (0)", co1_list_after)
        self.assertNotIn(reverse("portal:teacher_classroom_detail", args=[classroom.pk]), co1_list_after)

        # co_teacher_2 retains full access unaffected
        self._login(self.co2_user)
        self.assertEqual(self.client.get(reverse("portal:teacher_classroom_detail", args=[classroom.pk])).status_code, 200)

        # Creator re-assigns co_teacher_1 cleanly -> regains access
        self._login(self.creator_user)
        readd_resp = self.client.post(
            add_url,
            data=json.dumps({"teacher_ids": [self.co_teacher_1.pk]}),
            content_type="application/json",
        )
        self.assertEqual(readd_resp.status_code, 200)
        self._login(self.co1_user)
        self.assertEqual(self.client.get(reverse("portal:teacher_classroom_detail", args=[classroom.pk])).status_code, 200)


class ScheduleLinkedAttendanceSystemTests(TestCase):
    """End-to-end verification of Schedule-linked Attendance, Manual Entry, Calculations, History, Policy, & Isolation."""

    def setUp(self):
        from accounts.models import LibraryRuleSettings
        from portal.models import Classroom, ClassroomEnrollment, ClassroomSubject, ClassroomTeacherAssignment
        from portal.services import provision_portal_account
        from subscriptions.models import Plan, Subscription

        self.admin_a = User.objects.create_user("sched_att_admin_a", password="!")
        self.lib_a = Library.objects.create(
            user=self.admin_a,
            library_name="Alipurduar Science Inst",
            institute_name="Alipurduar Science Inst",
            institute_type="Institution",
            institute_email="inst.a@example.test",
            address="Station Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        LibraryRuleSettings.objects.update_or_create(library=self.lib_a, defaults={"is_setup_complete": True})
        ent_plan = Plan.objects.filter(allow_student_portal=True, allow_teacher_portal=True).first()
        if ent_plan:
            Subscription.objects.update_or_create(library=self.lib_a, defaults={"plan": ent_plan, "is_active": True})

        self.math_teacher = Member.objects.create(
            owner=self.admin_a, member_id="DGSAT01", role="teacher",
            first_name="Arindam", last_name="Sen", email="arindam@example.test",
            phone="9000010001", date_of_birth=date(1985, 1, 1), status="active",
        )
        self.phys_teacher = Member.objects.create(
            owner=self.admin_a, member_id="DGSAT02", role="teacher",
            first_name="Neha", last_name="Gupta", email="neha@example.test",
            phone="9000010002", date_of_birth=date(1987, 2, 2), status="active",
        )
        self.stu_1 = Member.objects.create(
            owner=self.admin_a, member_id="DGSAS01", role="student", roll_number="1",
            first_name="Ayan", last_name="Roy", email="ayan@example.test",
            phone="9000010101", date_of_birth=date(2005, 3, 3), status="active",
        )
        self.stu_2 = Member.objects.create(
            owner=self.admin_a, member_id="DGSAS02", role="student", roll_number="2",
            first_name="Bina", last_name="Das", email="bina@example.test",
            phone="9000010102", date_of_birth=date(2005, 4, 4), status="active",
        )
        self.u_math, _, _ = provision_portal_account(self.math_teacher, library=self.lib_a, send_email=False)
        self.u_phys, _, _ = provision_portal_account(self.phys_teacher, library=self.lib_a, send_email=False)
        self.u_s1, _, _ = provision_portal_account(self.stu_1, library=self.lib_a, send_email=False)
        self.u_s2, _, _ = provision_portal_account(self.stu_2, library=self.lib_a, send_email=False)
        for u in (self.u_math, self.u_phys, self.u_s1, self.u_s2):
            u.set_password("pw123")
            u.save()

        self.classroom = Classroom.objects.create(
            library=self.lib_a, teacher=self.math_teacher, name="Class XII Science", section="Batch A"
        )
        self.math_subj = ClassroomSubject.objects.create(library=self.lib_a, classroom=self.classroom, name="Mathematics", code="MTH12")
        self.phys_subj = ClassroomSubject.objects.create(library=self.lib_a, classroom=self.classroom, name="Physics", code="PHY12")
        ClassroomTeacherAssignment.objects.create(classroom=self.classroom, teacher=self.math_teacher, subject=self.math_subj, is_class_teacher=True)
        ClassroomTeacherAssignment.objects.create(classroom=self.classroom, teacher=self.phys_teacher, subject=self.phys_subj, is_class_teacher=False)
        ClassroomEnrollment.objects.create(classroom=self.classroom, student=self.stu_1)
        ClassroomEnrollment.objects.create(classroom=self.classroom, student=self.stu_2)

        # Second institution for cross-tenant isolation
        self.admin_b = User.objects.create_user("sched_att_admin_b", password="!")
        self.lib_b = Library.objects.create(
            user=self.admin_b, library_name="Siliguri Inst", institute_name="Siliguri Inst",
            institute_type="Institution", institute_email="inst.b@example.test",
            address="Hill Cart Road", district="Darjeeling", state="WB", country="India",
        )
        LibraryRuleSettings.objects.update_or_create(library=self.lib_b, defaults={"is_setup_complete": True})

    def _login(self, user, password="pw123"):
        self.client.logout()
        self.assertTrue(self.client.login(username=user.username, password=password))

    def test_complete_schedule_attendance_calculation_policy_history_and_isolation(self):
        from datetime import time
        from django.db import IntegrityError, transaction as db_tx
        from .classroom_services import get_student_attendance_context
        from .models import (
            ClassroomAttendanceHistory,
            ClassroomAttendancePolicy,
            ClassroomAttendanceRecord,
            ClassroomAttendanceSession,
            ClassroomSchedule,
        )

        day_main = date.today()
        day_past = date.today() - timedelta(days=5)
        day_future = date.today() + timedelta(days=2)

        # 1. Schedule 3 Mathematics classes + 1 Physics class on the same day + 1 extra Pending + 1 Cancelled + 1 Rescheduled
        s_m1 = ClassroomSchedule.objects.create(
            library=self.lib_a, classroom=self.classroom, subject=self.math_subj, teacher=self.math_teacher,
            class_mode=ClassroomSchedule.MODE_PHYSICAL, location="Campus", room_number="101",
            class_date=day_main, start_time=time(9, 0), end_time=time(10, 0), topic="Algebra",
        )
        s_m2 = ClassroomSchedule.objects.create(
            library=self.lib_a, classroom=self.classroom, subject=self.math_subj, teacher=self.math_teacher,
            class_mode=ClassroomSchedule.MODE_PHYSICAL, location="Campus", room_number="101",
            class_date=day_main, start_time=time(10, 0), end_time=time(11, 0), topic="Geometry",
        )
        s_phys = ClassroomSchedule.objects.create(
            library=self.lib_a, classroom=self.classroom, subject=self.phys_subj, teacher=self.phys_teacher,
            class_mode=ClassroomSchedule.MODE_PHYSICAL, location="Campus", room_number="Lab 2",
            class_date=day_main, start_time=time(11, 0), end_time=time(12, 0), topic="Electricity",
        )
        s_m3 = ClassroomSchedule.objects.create(
            library=self.lib_a, classroom=self.classroom, subject=self.math_subj, teacher=self.math_teacher,
            class_mode=ClassroomSchedule.MODE_PHYSICAL, location="Campus", room_number="101",
            class_date=day_main, start_time=time(13, 0), end_time=time(14, 0), topic="Trigonometry",
        )
        s_pending = ClassroomSchedule.objects.create(
            library=self.lib_a, classroom=self.classroom, subject=self.phys_subj, teacher=self.phys_teacher,
            class_mode=ClassroomSchedule.MODE_PHYSICAL, location="Campus", room_number="Lab 2",
            class_date=day_future, start_time=time(9, 0), end_time=time(10, 0), topic="Magnetism",
        )
        s_cancel = ClassroomSchedule.objects.create(
            library=self.lib_a, classroom=self.classroom, subject=self.phys_subj, teacher=self.phys_teacher,
            class_mode=ClassroomSchedule.MODE_PHYSICAL, location="Campus", room_number="Lab 2",
            class_date=day_future, start_time=time(11, 0), end_time=time(12, 0), topic="Optics",
        )

        # Scenario 4 & 8 & 2: Take Attendance from Scheduled Class s_m1 (auto-fetched, 1.5 hr actual duration, multiple topics -> 1 session!)
        self._login(self.u_math)
        prefill_html = self.client.get(
            reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + f"?tab=attendance&take_schedule={s_m1.pk}"
        ).content.decode("utf-8")
        self.assertIn("Scheduled Class Auto-Loaded", prefill_html)
        self.assertIn("Algebra", prefill_html)

        save_url = reverse("portal:teacher_save_attendance", args=[self.classroom.pk])
        r1 = self.client.post(save_url, {
            "schedule_id": str(s_m1.pk),
            "attendance_date": day_main.isoformat(),
            "subject": str(self.math_subj.pk),
            "notes": "Algebra, Quadratic Equations",
            "actual_start_time": "09:00",
            "actual_end_time": "10:30",
            f"status_{self.stu_1.pk}": "present",
            f"status_{self.stu_2.pk}": "absent",
            f"remarks_{self.stu_2.pk}": "Fever",
        })
        self.assertEqual(r1.status_code, 302)
        s_m1.refresh_from_db()
        self.assertEqual(s_m1.status, ClassroomSchedule.STATUS_CONDUCTED)
        sess_m1 = s_m1.attendance_session
        self.assertEqual(sess_m1.source, ClassroomAttendanceSession.SOURCE_SCHEDULED)
        self.assertEqual(sess_m1.topic_list, ["Algebra", "Quadratic Equations"])
        self.assertTrue(sess_m1.is_countable)

        # Scenarios 1 & 3: Take Attendance for s_m2, s_m3 (same day Math!) and s_phys (Physics!)
        for sc, s1_st, s2_st, actor in (
            (s_m2, "present", "present", self.u_math),
            (s_m3, "present", "absent", self.u_math),
            (s_phys, "absent", "present", self.u_phys),
        ):
            self._login(actor)
            resp = self.client.post(save_url, {
                "schedule_id": str(sc.pk),
                "attendance_date": day_main.isoformat(),
                "subject": str(sc.subject_id),
                f"status_{self.stu_1.pk}": s1_st,
                f"status_{self.stu_2.pk}": s2_st,
            })
            self.assertEqual(resp.status_code, 302)
        self.assertEqual(ClassroomAttendanceSession.objects.filter(classroom=self.classroom, attendance_date=day_main).count(), 4)

        # Scenario 5: Manual Attendance Entry on past date (day_past)
        self._login(self.u_math)
        r_manual = self.client.post(save_url, {
            "attendance_date": day_past.isoformat(),
            "subject": str(self.math_subj.pk),
            "notes": "Revision Past Class",
            f"status_{self.stu_1.pk}": "present",
            f"status_{self.stu_2.pk}": "present",
        })
        self.assertEqual(r_manual.status_code, 302)
        manual_sess = ClassroomAttendanceSession.objects.get(classroom=self.classroom, attendance_date=day_past)
        self.assertEqual(manual_sess.source, ClassroomAttendanceSession.SOURCE_MANUAL)

        # Scenario 6: Duplicate attempt via Manual Attendance for already-completed Scheduled Class MUST be rejected!
        match_resp = self.client.get(
            reverse("portal:teacher_attendance_match_schedule_api", args=[self.classroom.pk])
            + f"?date={day_main.isoformat()}&subject={self.math_subj.pk}"
        )
        self.assertEqual(match_resp.status_code, 200)
        self.assertEqual(len(match_resp.json()["schedules"]), 3)
        self.assertTrue(all(x["attendance_completed"] for x in match_resp.json()["schedules"]))

        dup_try = self.client.post(save_url, {
            "schedule_id": str(s_m1.pk),
            "attendance_date": day_main.isoformat(),
            "subject": str(self.math_subj.pk),
            f"status_{self.stu_1.pk}": "absent",
        }, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(dup_try.status_code, 400)
        self.assertEqual(ClassroomAttendanceSession.objects.filter(schedule=s_m1).count(), 1)

        # Scenario 7: DB UniqueConstraint blocks duplicate student record inside same session
        with self.assertRaises(IntegrityError):
            with db_tx.atomic():
                ClassroomAttendanceRecord.objects.create(
                    library=self.lib_a, classroom=self.classroom, session=sess_m1,
                    student=self.stu_1, status="absent",
                )

        # Scenario 9 & 10: Cancelled, Not Conducted, Rescheduled, & Pending classes NEVER enter calculations
        self._login(self.u_phys)
        self.client.post(reverse("portal:teacher_schedule_action", args=[s_cancel.pk]), {"action": "cancel"})
        s_cancel.refresh_from_db()
        self.assertEqual(s_cancel.status, ClassroomSchedule.STATUS_CANCELLED)

        # Mark an extra manual Physics class as Not Conducted -> not_applicable, excluded from %
        self.client.post(save_url, {
            "attendance_date": (day_past - timedelta(days=1)).isoformat(),
            "subject": str(self.phys_subj.pk),
            "class_status": "not_conducted",
            "allow_extra_session": "1",
        })

        # Reschedule s_pending -> old marked Rescheduled, new schedule created (Pending)
        self.client.post(reverse("portal:teacher_schedule_action", args=[s_pending.pk]), {
            "action": "reschedule",
            "new_date": (day_future + timedelta(days=1)).isoformat(),
            "new_start_time": "10:00",
            "new_end_time": "11:00",
            "new_topic": "Magnetism Revised",
        })
        s_pending.refresh_from_db()
        self.assertEqual(s_pending.status, ClassroomSchedule.STATUS_RESCHEDULED)

        # Scenario 12 & 13: Verify Session-based Subject-wise & Overall % (Present Sessions / Total Sessions * 100)
        # from batch start regardless of joining date, plus Minimum Policy checks!
        day_absent = date.today() - timedelta(days=3)
        self._login(self.u_math)
        self.client.post(save_url, {
            "attendance_date": day_absent.isoformat(),
            "subject": str(self.math_subj.pk),
            "notes": "Calculus",
            f"status_{self.stu_1.pk}": "absent",
            f"status_{self.stu_2.pk}": "present",
        })
        self._login(self.u_phys)
        self.client.post(save_url, {
            "attendance_date": day_absent.isoformat(),
            "subject": str(self.phys_subj.pk),
            "notes": "Waves",
            f"status_{self.stu_1.pk}": "absent",
            f"status_{self.stu_2.pk}": "absent",
        })

        # stu_1: Math = 4/5 (80.0%), Physics = 0/2 (0.0%), Overall = 4/7 (57.1%)
        # stu_2: Math = 3/5 (60.0%), Physics = 1/2 (50.0%), Overall = 4/7 (57.1%)
        s1_ctx = get_student_attendance_context(self.classroom, self.stu_1)
        s2_ctx = get_student_attendance_context(self.classroom, self.stu_2)
        self.assertEqual(s1_ctx["overall"]["total_sessions"], 7)
        self.assertEqual(s1_ctx["overall"]["present_sessions"], 4)
        self.assertEqual(s1_ctx["overall"]["absent_sessions"], 3)
        self.assertEqual(s1_ctx["overall"]["attendance_percentage"], 57.1)
        self.assertFalse(s1_ctx["overall"]["requirement_met"])  # Overall 57.1% < 75%
        self.assertTrue(s1_ctx["any_subject_not_met"])         # Physics 0% < 75%
        self.assertFalse(s1_ctx["overall_eligibility_met"])
        s1_math_row = next(r for r in s1_ctx["subject_summaries"] if r["subject_name"] == "Mathematics")
        s1_phys_row = next(r for r in s1_ctx["subject_summaries"] if r["subject_name"] == "Physics")
        self.assertEqual(s1_math_row["metrics"]["attendance_percentage"], 80.0)
        self.assertEqual(s1_phys_row["metrics"]["attendance_percentage"], 0.0)

        self.assertEqual(s2_ctx["overall"]["total_sessions"], 7)
        self.assertEqual(s2_ctx["overall"]["present_sessions"], 4)
        self.assertEqual(s2_ctx["overall"]["attendance_percentage"], 57.1)
        self.assertFalse(s2_ctx["overall"]["requirement_met"])
        self.assertTrue(s2_ctx["any_subject_not_met"])
        self.assertFalse(s2_ctx["overall_eligibility_met"])

        # Scenario 11: Edit existing attendance -> recalculates percentages & writes ClassroomAttendanceHistory
        self._login(self.u_phys)
        edit_resp = self.client.post(save_url, {
            "session_id": str(s_phys.attendance_session.pk),
            "attendance_date": day_main.isoformat(),
            "subject": str(self.phys_subj.pk),
            f"status_{self.stu_1.pk}": "present",
            f"status_{self.stu_2.pk}": "present",
        })
        self.assertEqual(edit_resp.status_code, 302)
        s1_after_edit = get_student_attendance_context(self.classroom, self.stu_1)
        s1_phys_after = next(r for r in s1_after_edit["subject_summaries"] if r["subject_name"] == "Physics")
        self.assertEqual(s1_phys_after["metrics"]["attendance_percentage"], 50.0)
        self.assertEqual(s1_after_edit["overall"]["attendance_percentage"], 71.4)  # 5 / 7 = 71.4%
        self.assertTrue(
            ClassroomAttendanceHistory.objects.filter(
                session=s_phys.attendance_session,
                student=self.stu_1,
                old_status="absent",
                new_status="present",
                changed_by=self.phys_teacher,
            ).exists()
        )

        # Scenario 13b: Late-joining student MUST still be calculated against ALL batch sessions from start!
        from members.models import Member
        from .classroom_services import (
            get_admin_attendance_dashboard_context,
            get_teacher_attendance_context,
        )
        stu_late = Member.objects.create(
            owner=self.admin_a, member_id="DGSAS03", role="student", roll_number="3",
            first_name="Chayan", last_name="Sen", email="chayan@example.test",
            phone="9000010103", date_of_birth=date(2005, 5, 5), status="active",
        )
        ClassroomEnrollment.objects.create(classroom=self.classroom, student=stu_late)
        day_late_join = date.today() - timedelta(days=4)
        self._login(self.u_math)
        r_late = self.client.post(save_url, {
            "attendance_date": day_late_join.isoformat(),
            "subject": str(self.math_subj.pk),
            "notes": "Post-joining class",
            f"status_{self.stu_1.pk}": "present",
            f"status_{self.stu_2.pk}": "present",
            f"status_{stu_late.pk}": "present",
        })
        self.assertEqual(r_late.status_code, 302)
        # Math now has 6 conducted & completed sessions, Physics has 2 -> Total = 8 sessions
        # stu_late: Math = 1/6 (16.7%), Physics = 0/2 (0.0%), Overall = 1/8 (12.5%)
        late_stu_ctx = get_student_attendance_context(self.classroom, stu_late)
        self.assertEqual(late_stu_ctx["overall"]["total_sessions"], 8)
        self.assertEqual(late_stu_ctx["overall"]["present_sessions"], 1)
        self.assertEqual(late_stu_ctx["overall"]["absent_sessions"], 7)
        self.assertEqual(late_stu_ctx["overall"]["attendance_percentage"], 12.5)
        late_math = next(r for r in late_stu_ctx["subject_summaries"] if r["subject_name"] == "Mathematics")
        late_phys = next(r for r in late_stu_ctx["subject_summaries"] if r["subject_name"] == "Physics")
        self.assertEqual(late_math["metrics"]["total_sessions"], 6)
        self.assertEqual(late_math["metrics"]["present_sessions"], 1)
        self.assertEqual(late_math["metrics"]["attendance_percentage"], 16.7)
        self.assertEqual(late_phys["metrics"]["total_sessions"], 2)
        self.assertEqual(late_phys["metrics"]["present_sessions"], 0)
        self.assertEqual(late_phys["metrics"]["attendance_percentage"], 0.0)

        # Verify Teacher & Admin contexts show identical batch-start percentages for stu_late
        t_ctx = get_teacher_attendance_context(self.classroom, member=self.math_teacher, is_admin=False)
        t_late_sum = next(s for s in t_ctx["student_summaries"] if s["student"].pk == stu_late.pk)
        self.assertEqual(t_late_sum["metrics"]["attendance_percentage"], 12.5)
        t_late_math = next(r for r in t_ctx["student_subject_report_rows"] if r["student"].pk == stu_late.pk and r["subject_name"] == "Mathematics")
        t_late_phys = next(r for r in t_ctx["student_subject_report_rows"] if r["student"].pk == stu_late.pk and r["subject_name"] == "Physics")
        self.assertEqual(t_late_math["metrics"]["attendance_percentage"], 16.7)
        self.assertEqual(t_late_phys["metrics"]["attendance_percentage"], 0.0)

        ov_ctx = get_admin_attendance_dashboard_context(self.lib_a)
        ov_late = next(s for s in ov_ctx["student_rows"] if s["student"].pk == stu_late.pk)
        self.assertEqual(ov_late["metrics"]["attendance_percentage"], 12.5)

        # Teacher configures Minimum Attendance Policy inside My Classrooms -> Attendance tab
        self._login(self.u_math)
        pol_resp = self.client.post(reverse("portal:teacher_save_attendance_policy"), {
            "classroom_id": "",
            "subject_id": "",
            "return_classroom_id": str(self.classroom.pk),
            "minimum_percentage": "80",
        })
        self.assertEqual(pol_resp.status_code, 302)
        self.assertIn(f"/portal/teacher/classrooms/{self.classroom.pk}/?tab=attendance", pol_resp["Location"])
        self.assertTrue(ClassroomAttendancePolicy.objects.filter(library=self.lib_a, minimum_percentage=80).exists())

        # Merged Attendance & Schedule Overview inside Teacher Classroom Detail + no duplicate sidebar page
        t_att_page = self.client.get(
            reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + "?tab=attendance"
        )
        self.assertEqual(t_att_page.status_code, 200)
        t_att_html = t_att_page.content.decode("utf-8")
        self.assertIn("Attendance &amp; Schedule Overview", t_att_html)
        self.assertIn('id="tcdToggleAttFilterBtn"', t_att_html)
        self.assertIn('id="tcdAttFilterDrawer"', t_att_html)
        self.assertIn('id="tcdOpenAttPolicyModalBtn"', t_att_html)
        self.assertIn('id="tcdAttPolicyModal"', t_att_html)
        self.assertIn("tcd-overview-kpis", t_att_html)
        self.assertIn("tcd-att-mini-grid", t_att_html)
        details_url = reverse("portal:teacher_overall_attendance_details", args=[self.classroom.pk])
        self.assertIn('id="tcdOverallAttendanceCard"', t_att_html)
        self.assertIn(details_url, t_att_html)
        # Only ONE unified table remains inside Attendance section (overview cards are compact non-table cards)
        att_sec = t_att_html.split('id="tcdAttendanceSection"', 1)[1].split('id="tcdAttModal"', 1)[0]
        self.assertEqual(att_sec.count("<table"), 1)
        # No separate Attendance & Policy link in Teacher Portal sidebar
        sidebar_part = t_att_html.split('class="portal-nav"', 1)[1].split("</nav>", 1)[0]
        self.assertNotIn("Attendance &amp; Policy", sidebar_part)

        # Overall Attendance Details Page: 3 stacked reports (Teacher Classes -> Subject-wise -> Student Eligibility)
        details_resp = self.client.get(details_url)
        self.assertEqual(details_resp.status_code, 200)
        d_html = details_resp.content.decode("utf-8")
        self.assertLess(d_html.index('id="secTeacherClasses"'), d_html.index('id="secSubjectStudent"'))
        self.assertLess(d_html.index('id="secSubjectStudent"'), d_html.index('id="secStudentEligibility"'))
        self.assertIn("Teacher-wise Class Attendance Report", d_html)
        self.assertIn("Subject-wise Student Attendance Report", d_html)
        self.assertIn("Student Eligibility Report", d_html)
        # Section 01 shows Subject-wise Overall for ONLY u_math's own 6 conducted & completed Math sessions (NOT date-wise, NOT Physics)
        sec1_table_part = d_html.split('id="sec1Table"', 1)[1].split("</table>", 1)[0]
        self.assertIn("Mathematics", sec1_table_part)
        self.assertNotIn("Physics", sec1_table_part)
        self.assertNotIn("Class Date", sec1_table_part)
        self.assertEqual(sec1_table_part.split("<tbody>", 1)[1].count("<tr"), 1)
        self.assertIn("6 Classes Conducted", d_html)
        # Section 02 & 03 verify all student subject percentages and eligibility
        self.assertIn("Chayan Sen", d_html)
        self.assertIn("16.7%", d_html)
        self.assertIn("Not Eligible", d_html)

        # Student Portal MUST NOT have access to Teacher Overall Attendance Details Page
        self._login(self.u_s1)
        stu_forbid_details = self.client.get(details_url)
        self.assertIn(stu_forbid_details.status_code, (302, 403, 404))
        self.assertNotIn("Teacher-wise Class Attendance Report", self.client.get(details_url, follow=True).content.decode("utf-8"))

        # Schedule tab also keeps filters tucked inside Filter toggle button
        self._login(self.u_math)
        t_sched_html = self.client.get(
            reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + "?tab=schedule"
        ).content.decode("utf-8")
        self.assertIn('id="tcdToggleSchedFilterBtn"', t_sched_html)
        self.assertIn('id="tcdSchedFilterDrawer"', t_sched_html)
        # Canonical Topic Dropdown + Create Topic UI & Duplicate Spelling Prevention
        self.assertIn('id="tcdSchedTopicSelect"', t_sched_html)
        self.assertIn('id="tcdSchedNewTopicToggleBtn"', t_sched_html)
        self.assertIn('id="tcdClassroomTopicsData"', t_sched_html)
        t_att_for_topics = self.client.get(
            reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + "?tab=attendance"
        ).content.decode("utf-8")
        self.assertIn('id="tcdAttTopicSelect"', t_att_for_topics)
        self.assertIn('id="tcdAttNewTopicToggleBtn"', t_att_for_topics)

        from .models import ClassroomTopic
        topic_api_url = reverse("portal:teacher_create_topic_api", args=[self.classroom.pk])
        t_res1 = self.client.post(topic_api_url, {
            "name": "Differential Calculus",
            "subject_id": str(self.math_subj.pk),
        })
        self.assertEqual(t_res1.status_code, 200)
        self.assertTrue(t_res1.json()["success"])
        self.assertTrue(t_res1.json()["created"])
        # Same topic with extra spaces / lowercase MUST reuse existing topic instead of duplicating
        t_res2 = self.client.post(topic_api_url, {
            "name": "  differential   calculus ",
            "subject_id": str(self.math_subj.pk),
        })
        self.assertEqual(t_res2.status_code, 200)
        self.assertTrue(t_res2.json()["success"])
        self.assertFalse(t_res2.json()["created"])
        self.assertEqual(t_res2.json()["topic"]["name"], "Differential Calculus")
        self.assertEqual(
            ClassroomTopic.objects.filter(
                classroom=self.classroom,
                subject=self.math_subj,
                normalized_name="differential calculus",
            ).count(),
            1,
        )

        # Admin sidebar must NOT contain Classroom Attendance button
        self._login(self.admin_a, "!")
        adm_dash_html = self.client.get(reverse("accounts:admin_dashboard")).content.decode("utf-8")
        self.assertNotIn("Classroom Attendance", adm_dash_html)
        self.assertNotIn("/portal/admin/attendance/", adm_dash_html)

        # Scenario 14: Subject permission & cross-institution isolation
        self._login(self.u_phys)
        forbid_math = self.client.post(save_url, {
            "schedule_id": str(s_m2.pk),
            "attendance_date": day_main.isoformat(),
            "subject": str(self.math_subj.pk),
            f"status_{self.stu_1.pk}": "absent",
        })
        self.assertEqual(forbid_math.status_code, 403)
        forbid_pol = self.client.post(reverse("portal:teacher_save_attendance_policy"), {
            "classroom_id": str(self.classroom.pk),
            "subject_id": str(self.math_subj.pk),
            "minimum_percentage": "70",
        })
        self.assertEqual(forbid_pol.status_code, 403)

        # Cross-institution teacher cannot view Library A classroom attendance overview
        from portal.services import provision_portal_account as _ppa
        t_b = Member.objects.create(
            owner=self.admin_b, member_id="DGSAT_B", role="teacher",
            first_name="Suman", last_name="Sen", email="suman.b@example.test",
            phone="9000099988", date_of_birth=date(1988, 3, 3), status="active",
        )
        u_t_b, _, _ = _ppa(t_b, library=self.lib_b, send_email=False)
        u_t_b.set_password("pw123")
        u_t_b.save()
        self._login(u_t_b)
        cross_cls_resp = self.client.get(
            reverse("portal:teacher_classroom_detail", args=[self.classroom.pk]) + "?tab=attendance"
        )
        self.assertEqual(cross_cls_resp.status_code, 404)
        self.assertEqual(self.client.get(details_url).status_code, 404)

