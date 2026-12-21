from datetime import date, timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from accounts.models import Library, LibraryRuleSettings
from books.models import Book, BookCopy
from dashboards.models import LibraryNotification
from members.models import Member
from portal.models import BookPreBooking
from portal.services import notify_next_prebooking_for_book


class AdminPreBookingAndNotificationsTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_user(
            username="LIBADMIN1",
            email="libadmin@example.com",
            password="!",
            first_name="Library",
            last_name="Admin",
        )
        self.library = Library.objects.create(
            user=self.admin_user,
            library_name="Alipurduar College Library",
            institute_type="Institution",
            institute_name="Alipurduar College",
            institute_email="libadmin@example.com",
            address="College Road",
            district="Alipurduar",
            state="West Bengal",
            country="India",
        )
        rules = LibraryRuleSettings.objects.get(library=self.library)
        rules.is_setup_complete = True
        rules.allow_advance_booking = True
        rules.save(update_fields=["is_setup_complete", "allow_advance_booking"])

        self.student_user = User.objects.create_user(
            username="USRSTU001",
            email="student@example.com",
            password="!",
            first_name="Riya",
            last_name="Sen",
        )
        self.student = Member.objects.create(
            owner=self.admin_user,
            user=self.student_user,
            member_id="STU001",
            first_name="Riya",
            last_name="Sen",
            email="student@example.com",
            phone="9876500001",
            date_of_birth=date(2005, 5, 14),
            gender="F",
            role="student",
            status="active",
        )

        self.teacher_user = User.objects.create_user(
            username="USRTCH001",
            email="teacher@example.com",
            password="!",
            first_name="Anirban",
            last_name="Das",
        )
        self.teacher = Member.objects.create(
            owner=self.admin_user,
            user=self.teacher_user,
            member_id="TCH001",
            first_name="Anirban",
            last_name="Das",
            email="teacher@example.com",
            phone="9876500002",
            date_of_birth=date(1986, 3, 21),
            gender="M",
            role="teacher",
            status="active",
        )

        self.book = Book.objects.create(
            owner=self.admin_user,
            title="Operating System Concepts",
            author="Silberschatz",
            isbn="9780134685991",
        )
        self.copy = BookCopy.objects.create(
            book=self.book,
            copy_id="DGALIBK1226001",
            status=BookCopy.Status.BORROWED,
        )

        # Second isolated library to ensure zero cross-tenant leakage
        self.other_admin = User.objects.create_user(
            username="LIBADMIN2",
            email="other@example.com",
            password="!",
        )
        self.other_library = Library.objects.create(
            user=self.other_admin,
            library_name="Other Town Library",
            institute_type="government_urban",
            institute_email="other@example.com",
            address="Road 2",
            district="Jalpaiguri",
            state="West Bengal",
            country="India",
        )
        other_rules = LibraryRuleSettings.objects.get(library=self.other_library)
        other_rules.is_setup_complete = True
        other_rules.save(update_fields=["is_setup_complete"])

    def test_student_and_teacher_prebookings_appear_on_admin_dashboard_and_notifications(self):
        # 1. Student places a pre-booking
        self.client.force_login(self.student_user)
        stu_resp = self.client.post(
            reverse("portal:student_prebook_book", kwargs={"book_id": self.book.pk})
        )
        self.assertRedirects(stu_resp, reverse("portal:student_prebookings"))

        # 2. Teacher can browse library books and place a pre-booking
        self.client.force_login(self.teacher_user)
        t_books = self.client.get(reverse("portal:teacher_books"))
        self.assertEqual(t_books.status_code, 200)
        self.assertContains(t_books, "Pre-Book")

        t_resp = self.client.post(
            reverse("portal:teacher_prebook_book", kwargs={"book_id": self.book.pk})
        )
        self.assertRedirects(t_resp, reverse("portal:teacher_prebookings"))

        t_list = self.client.get(reverse("portal:teacher_prebookings"))
        self.assertEqual(t_list.status_code, 200)
        self.assertContains(t_list, "Operating System Concepts")

        # 3. Verify 2 BookPreBooking rows + 2 LibraryNotification rows created for library admin
        self.assertEqual(BookPreBooking.objects.filter(library=self.library).count(), 2)
        self.assertEqual(
            LibraryNotification.objects.filter(library=self.library, is_read=False).count(),
            2,
        )

        # 4. Log in as Library Admin -> Admin Dashboard shows both pre-bookings, bell icon, and notification bar
        self.client.force_login(self.admin_user)
        dash_resp = self.client.get(reverse("dashboard:admin_dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        html = dash_resp.content.decode("utf-8")
        self.assertIn("Book Pre-Bookings Queue", html)
        self.assertIn("Riya Sen", html)
        self.assertIn("STU001", html)
        self.assertIn("Anirban Das", html)
        self.assertIn("TCH001", html)
        self.assertIn("Operating System Concepts", html)
        self.assertIn('id="adminNotifBell"', html)
        self.assertIn('id="siteNotifBar"', html)
        self.assertIn(reverse("dashboard:notifications"), html)

        # 5. Notifications Page lists both Student & Teacher pre-booking alerts and filter works
        notif_resp = self.client.get(reverse("dashboard:notifications") + "?filter=prebookings")
        self.assertEqual(notif_resp.status_code, 200)
        notif_html = notif_resp.content.decode("utf-8")
        self.assertIn("Riya Sen", notif_html)
        self.assertIn("Anirban Das", notif_html)
        self.assertIn("New Pre-Booking (Student)", notif_html)
        self.assertIn("New Pre-Booking (Teacher / Faculty)", notif_html)

        # 6. Mark single notification read and Mark All Read
        first_notif = LibraryNotification.objects.filter(library=self.library).last()
        self.client.post(reverse("dashboard:notification_read", kwargs={"pk": first_notif.pk}))
        first_notif.refresh_from_db()
        self.assertTrue(first_notif.is_read)

        self.client.post(reverse("dashboard:notifications_read_all"))
        self.assertEqual(
            LibraryNotification.objects.filter(library=self.library, is_read=False).count(),
            0,
        )

        # 7. Tenant isolation: Other Library Admin must not see these pre-bookings or notifications
        self.client.force_login(self.other_admin)
        other_dash = self.client.get(reverse("dashboard:admin_dashboard"))
        self.assertEqual(other_dash.status_code, 200)
        other_html = other_dash.content.decode("utf-8")
        self.assertNotIn("Riya Sen", other_html)
        self.assertNotIn("Anirban Das", other_html)

    def test_returned_book_promotes_prebooking_and_creates_ready_admin_notification(self):
        pb = BookPreBooking.objects.create(
            library=self.library,
            book=self.book,
            member=self.teacher,
            status=BookPreBooking.STATUS_PENDING,
        )
        self.copy.status = BookCopy.Status.AVAILABLE
        self.copy.save(update_fields=["status"])

        promoted = notify_next_prebooking_for_book(self.library, self.book)
        self.assertIsNotNone(promoted)
        pb.refresh_from_db()
        self.assertEqual(pb.status, BookPreBooking.STATUS_READY)
        self.assertTrue(
            LibraryNotification.objects.filter(
                library=self.library,
                notif_type=LibraryNotification.TYPE_PREBOOKING_READY,
                member=self.teacher,
                book=self.book,
            ).exists()
        )
