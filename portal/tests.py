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
from .models import BookPreBooking, Classroom, ClassroomEnrollment, PortalNotification, StudyMaterial
from .services import notify_next_prebooking_for_book, provision_portal_account


def _sync_send_basic_email(subject, plain_message, html_message, recipient):
    """Run email sending synchronously in tests so mail.outbox captures messages deterministically."""
    email_service._send_email_task(subject, plain_message, html_message, recipient)
    return True


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PortalAndSubscriptionWorkflowTests(TestCase):
    def setUp(self):
        self.basic_plan = Plan.objects.create(
            name="Basic",
            slug="basic",
            tier=Plan.TIER_BASIC,
            price=499,
            duration_days=30,
        )
        self.pro_plan = Plan.objects.create(
            name="Pro Campus",
            slug="pro",
            tier=Plan.TIER_PRO,
            price=1499,
            duration_days=30,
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
                "max_staff": 5,
                "allow_student_portal": True,
                "allow_teacher_portal": False,
                "allow_member_portal": True,
                "allow_advance_booking": True,
                "allow_reports": True,
                "is_active": True,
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
        with patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email):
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
            duration_days=30,
            is_active=True,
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
