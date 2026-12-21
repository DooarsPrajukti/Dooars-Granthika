import re
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core import email_service
from .models import StaffMember, StaffRole

User = get_user_model()


def _sync_send_basic_email(subject, plain_message, html_message, recipient):
    email_service._send_email_task(subject, plain_message, html_message, recipient)
    return True


def _extract_otp_from_mail(mail_message):
    match = re.search(r"\b(\d{6})\b", mail_message.subject)
    if match:
        return match.group(1)
    match = re.search(r"\b(\d{6})\b", mail_message.body)
    return match.group(1) if match else ""


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class SuperuserAuthAndAccessControlTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.role = StaffRole.objects.create(
            name='Support Engineer',
            slug='support-engineer',
            department='support',
            level=3,
            is_active=True,
        )

    def test_homepage_has_only_footer_yellow_login_button(self):
        resp = self.client.get(reverse('home'))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        self.assertNotIn('id="superuserBtn"', html)
        self.assertNotIn('Superuser Access', html)
        self.assertNotIn('Superuser Portal', html)
        self.assertIn('class="btn-footer-login"', html)
        self.assertIn('Dooars-Granthika Login', html)
        self.assertIn(reverse('superuser:login'), html)

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_superuser_otp_self_registration_and_otp_login(self, _mock_mail):
        # Step 1: Request registration OTP (no password needed)
        resp = self.client.post(reverse('superuser:register'), {
            'action': 'send_otp',
            'first_name': 'Main',
            'last_name': 'Admin',
            'username': 'rootadmin',
            'email': 'root@example.com',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        reg_otp = _extract_otp_from_mail(mail.outbox[-1])
        self.assertEqual(len(reg_otp), 6)

        # Wrong OTP fails
        bad_verify = self.client.post(reverse('superuser:register'), {
            'action': 'verify_otp',
            'otp_code': '000000',
        })
        self.assertEqual(bad_verify.status_code, 200)
        self.assertFalse(User.objects.filter(username='rootadmin').exists())

        # Correct OTP creates superuser and logs in
        ok_verify = self.client.post(reverse('superuser:register'), {
            'action': 'verify_otp',
            'otp_code': reg_otp,
        })
        self.assertRedirects(ok_verify, reverse('superuser:dashboard'))
        su = User.objects.get(username='rootadmin')
        self.assertTrue(su.is_superuser)
        self.assertFalse(su.has_usable_password())

        # Logout and verify unauthenticated user cannot register another superuser
        self.client.get(reverse('superuser:logout'))
        resp2 = self.client.post(reverse('superuser:register'), {
            'action': 'send_otp',
            'username': 'attacker',
            'email': 'att@example.com',
        })
        self.assertRedirects(resp2, reverse('superuser:login'))
        self.assertFalse(User.objects.filter(username='attacker').exists())

        # Superuser login via Email ID + OTP
        login_page = self.client.get(reverse('superuser:login'))
        self.assertEqual(login_page.status_code, 200)
        self.assertIn('Dooars-Granthika Login', login_page.content.decode('utf-8'))

        req_otp = self.client.post(reverse('superuser:login'), {
            'action': 'send_otp',
            'username': 'root@example.com',
        })
        self.assertEqual(req_otp.status_code, 200)
        login_otp = _extract_otp_from_mail(mail.outbox[-1])

        verify_login = self.client.post(reverse('superuser:login'), {
            'action': 'verify_otp',
            'otp_code': login_otp,
        })
        self.assertRedirects(verify_login, reverse('superuser:dashboard'))

        # Also verify login via User ID (username) + OTP
        self.client.get(reverse('superuser:logout'))
        self.client.post(reverse('superuser:login'), {
            'action': 'send_otp',
            'username': 'rootadmin',
        })
        login_otp2 = _extract_otp_from_mail(mail.outbox[-1])
        verify_login2 = self.client.post(reverse('superuser:login'), {
            'action': 'verify_otp',
            'otp_code': login_otp2,
        })
        self.assertRedirects(verify_login2, reverse('superuser:dashboard'))

    @patch("core.email_service.send_basic_email", side_effect=_sync_send_basic_email)
    def test_separate_staff_otp_login_and_granular_permissions(self, _mock_mail):
        superuser = User.objects.create_superuser(
            username='boss',
            email='boss@example.com',
            password=None,
        )
        staff_user = User.objects.create_user(
            username='staff1',
            email='staff1@example.com',
            password=None,
            first_name='Riya',
            last_name='Sen',
        )
        staff = StaffMember.objects.create(
            user=staff_user,
            primary_role=self.role,
            can_access_portal=False,
            access_permissions={},
        )

        self.assertEqual(self.client.get(reverse('superuser:staff_login')).status_code, 200)
        self.assertEqual(self.client.get('/staff/login/').status_code, 200)

        # Denied when can_access_portal is False (OTP not even issued)
        denied_resp = self.client.post(reverse('superuser:staff_login'), {
            'action': 'send_otp',
            'identifier': staff.employee_id,
        })
        self.assertEqual(denied_resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

        # Superuser enables portal access + specific permissions
        self.client.force_login(superuser)
        self.client.post(reverse('superuser:staff_access_update', args=[staff.pk]), {
            'can_access_portal': 'on',
            'perm_can_view_libraries': 'on',
            'perm_can_view_tasks': 'on',
        })
        staff.refresh_from_db()
        self.assertTrue(staff.can_access_portal)
        self.client.logout()

        # Staff cannot request OTP on Superuser login page
        su_login_attempt = self.client.post(reverse('superuser:login'), {
            'action': 'send_otp',
            'username': 'staff1@example.com',
        })
        self.assertEqual(su_login_attempt.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

        # Staff logs in via separate staff login page using Employee ID + Email OTP
        send_resp = self.client.post(reverse('superuser:staff_login'), {
            'action': 'send_otp',
            'identifier': staff.employee_id,
        })
        self.assertEqual(send_resp.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        staff_otp = _extract_otp_from_mail(mail.outbox[-1])

        ok_resp = self.client.post(reverse('superuser:staff_login'), {
            'action': 'verify_otp',
            'otp_code': staff_otp,
        })
        self.assertRedirects(ok_resp, reverse('superuser:dashboard'))

        # Staff can access granted views
        self.assertEqual(self.client.get(reverse('superuser:libraries_list')).status_code, 200)
        self.assertEqual(self.client.get(reverse('superuser:tasks_list')).status_code, 200)

        # Staff is blocked from non-granted views & superuser-only views
        self.assertRedirects(
            self.client.get(reverse('superuser:transactions_list')),
            reverse('superuser:dashboard'),
        )
        self.assertRedirects(
            self.client.get(reverse('superuser:roles_list')),
            reverse('superuser:dashboard'),
        )
