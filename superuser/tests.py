from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from .models import StaffMember, StaffRole

User = get_user_model()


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
        # Header & hero should not contain Superuser button or Superuser Access
        self.assertNotIn('id="superuserBtn"', html)
        self.assertNotIn('Superuser Access', html)
        self.assertNotIn('Superuser Portal', html)
        # Footer should contain yellow Dooars-Granthika Login button
        self.assertIn('class="btn-footer-login"', html)
        self.assertIn('Dooars-Granthika Login', html)
        self.assertIn(reverse('superuser:login'), html)

    def test_superuser_self_registration_and_login(self):
        # First-time superuser registration works
        resp = self.client.post(reverse('superuser:register'), {
            'first_name': 'Main',
            'last_name': 'Admin',
            'username': 'rootadmin',
            'email': 'root@example.com',
            'password': 'StrongPassword123',
            'confirm_password': 'StrongPassword123',
        })
        self.assertRedirects(resp, reverse('superuser:dashboard'))
        su = User.objects.get(username='rootadmin')
        self.assertTrue(su.is_superuser)

        # Logout and verify unauthenticated user cannot register another superuser
        self.client.get(reverse('superuser:logout'))
        resp2 = self.client.post(reverse('superuser:register'), {
            'username': 'attacker',
            'email': 'att@example.com',
            'password': 'StrongPassword123',
            'confirm_password': 'StrongPassword123',
        })
        self.assertRedirects(resp2, reverse('superuser:login'))
        self.assertFalse(User.objects.filter(username='attacker').exists())

        # Superuser login page works and renders Dooars-Granthika Login
        login_page = self.client.get(reverse('superuser:login'))
        self.assertEqual(login_page.status_code, 200)
        self.assertIn('Dooars-Granthika Login', login_page.content.decode('utf-8'))

        login_resp = self.client.post(reverse('superuser:login'), {
            'username': 'rootadmin',
            'password': 'StrongPassword123',
        })
        self.assertRedirects(login_resp, reverse('superuser:dashboard'))

    def test_separate_staff_login_and_granular_permissions(self):
        superuser = User.objects.create_superuser(
            username='boss',
            email='boss@example.com',
            password='BossPassword123',
        )
        staff_user = User.objects.create_user(
            username='staff1',
            email='staff1@example.com',
            password='StaffPassword123',
            first_name='Riya',
            last_name='Sen',
        )
        staff = StaffMember.objects.create(
            user=staff_user,
            primary_role=self.role,
            can_access_portal=False,
            access_permissions={},
        )

        # Staff login page is accessible at both /superuser/staff/login/ and /staff/login/
        self.assertEqual(self.client.get(reverse('superuser:staff_login')).status_code, 200)
        self.assertEqual(self.client.get('/staff/login/').status_code, 200)

        # Denied when can_access_portal is False
        denied_resp = self.client.post(reverse('superuser:staff_login'), {
            'identifier': staff.employee_id,
            'password': 'StaffPassword123',
        })
        self.assertEqual(denied_resp.status_code, 200)
        self.assertFalse('_auth_user_id' in self.client.session)

        # Staff cannot sign in on the Superuser login page even if portal access is enabled
        self.client.force_login(superuser)
        self.client.post(reverse('superuser:staff_access_update', args=[staff.pk]), {
            'can_access_portal': 'on',
            'perm_can_view_libraries': 'on',
            'perm_can_view_tasks': 'on',
        })
        staff.refresh_from_db()
        self.assertTrue(staff.can_access_portal)
        self.assertTrue(staff.has_perm_flag('can_view_libraries'))
        self.assertFalse(staff.has_perm_flag('can_view_billing'))
        self.client.logout()

        su_login_attempt = self.client.post(reverse('superuser:login'), {
            'username': 'staff1',
            'password': 'StaffPassword123',
        })
        self.assertEqual(su_login_attempt.status_code, 200)
        self.assertFalse('_auth_user_id' in self.client.session)

        # Staff logs in via separate staff login page using Employee ID
        ok_resp = self.client.post(reverse('superuser:staff_login'), {
            'identifier': staff.employee_id,
            'password': 'StaffPassword123',
        })
        self.assertRedirects(ok_resp, reverse('superuser:dashboard'))

        # Staff can access granted views
        self.assertEqual(self.client.get(reverse('superuser:libraries_list')).status_code, 200)
        self.assertEqual(self.client.get(reverse('superuser:tasks_list')).status_code, 200)

        # Staff is blocked from non-granted views & superuser-only views
        billing_resp = self.client.get(reverse('superuser:transactions_list'))
        self.assertRedirects(billing_resp, reverse('superuser:dashboard'))

        roles_resp = self.client.get(reverse('superuser:roles_list'))
        self.assertRedirects(roles_resp, reverse('superuser:dashboard'))

        access_resp = self.client.post(reverse('superuser:staff_access_update', args=[staff.pk]), {
            'mode': 'toggle',
        })
        self.assertRedirects(access_resp, reverse('superuser:dashboard'))
