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

        # Admin marks Ordered -> PortalNotification sent
        self.client.force_login(self.admin)
        adm_resp = self.client.post(
            reverse("books:acquisition_requests"),
            {"request_id": acq.pk, "status": "ordered", "admin_note": "Ordered 3 copies"},
        )
        self.assertRedirects(adm_resp, reverse("books:acquisition_requests"))
        acq.refresh_from_db()
        self.assertEqual(acq.status, BookAcquisitionRequest.STATUS_ORDERED)
        self.assertTrue(
            PortalNotification.objects.filter(member=self.teacher, title__icontains="Clean Architecture").exists()
        )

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
