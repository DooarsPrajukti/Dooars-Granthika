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
        # Step 0: Registration GET and validation-error re-render MUST work cleanly without manual employee_id input
        reg_get = self.client.get(reverse('superuser:register'))
        self.assertEqual(reg_get.status_code, 200)
        self.assertNotIn('name="employee_id"', reg_get.content.decode('utf-8'))
        reg_err = self.client.post(reverse('superuser:register'), {
            'action': 'send_otp',
            'founder_title': 'CEO & Founder',
            'email': 'invalid-email',
        })
        self.assertEqual(reg_err.status_code, 200)
        self.assertEqual(self.client.get(reverse('superuser:staff_login')).status_code, 200)

        # Step 1: Request registration OTP (manual employee_id in POST is ignored; auto-generated EMP-XXXXXX)
        resp = self.client.post(reverse('superuser:register'), {
            'action': 'send_otp',
            'founder_title': 'CEO & Founder',
            'employee_id': 'CUSTOM-BAD-ID',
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
        self.assertFalse(User.objects.filter(email='root@example.com').exists())

        # Correct OTP creates superuser with auto-generated EMP-XXXXXX Employee ID and logs in
        ok_verify = self.client.post(reverse('superuser:register'), {
            'action': 'verify_otp',
            'otp_code': reg_otp,
        })
        self.assertRedirects(ok_verify, reverse('superuser:dashboard'))
        su = User.objects.get(email='root@example.com')
        self.assertTrue(su.is_superuser)
        self.assertFalse(su.has_usable_password())
        self.assertRegex(su.username, r'^EMP-[0-9A-F]{6}$')
        self.assertNotEqual(su.username, 'CUSTOM-BAD-ID')
        # Registration confirmation email with Employee ID sent
        self.assertEqual(mail.outbox[-1].to, ['root@example.com'])
        self.assertIn('Registration Confirmed', mail.outbox[-1].subject)
        self.assertIn('Employee ID', mail.outbox[-1].body)
        self.assertIn(su.username, mail.outbox[-1].body)

        # Logout (POST-only for CSRF protection) and verify unauthenticated user cannot register another superuser
        self.client.post(reverse('superuser:logout'))
        resp2 = self.client.post(reverse('superuser:register'), {
            'action': 'send_otp',
            'email': 'att@example.com',
        })
        self.assertRedirects(resp2, reverse('superuser:login'))
        self.assertFalse(User.objects.filter(email='att@example.com').exists())

        # Superuser login page works and renders Dooars-Granthika Login
        login_page = self.client.get(reverse('superuser:login'))
        self.assertEqual(login_page.status_code, 200)
        self.assertIn('Dooars-Granthika Login', login_page.content.decode('utf-8'))

        # Email login MUST be rejected on Dooars-Granthika Login (Employee ID only)
        before_count = len(mail.outbox)
        email_attempt = self.client.post(reverse('superuser:login'), {
            'action': 'send_otp',
            'employee_id': 'root@example.com',
        })
        self.assertEqual(email_attempt.status_code, 200)
        self.assertEqual(len(mail.outbox), before_count)

        # Login via auto-generated Employee ID + OTP succeeds
        self.client.post(reverse('superuser:login'), {
            'action': 'send_otp',
            'employee_id': su.username,
        })
        login_otp = _extract_otp_from_mail(mail.outbox[-1])
        verify_login = self.client.post(reverse('superuser:login'), {
            'action': 'verify_otp',
            'otp_code': login_otp,
        })
        self.assertRedirects(verify_login, reverse('superuser:dashboard'))
        # Login confirmation email sent to superuser email
        self.assertEqual(mail.outbox[-1].to, ['root@example.com'])
        self.assertIn('Login Confirmation', mail.outbox[-1].subject)
        self.assertIn(su.username, mail.outbox[-1].body)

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

        # Denied when using Email ID or separate username (strictly Employee ID only)
        email_attempt = self.client.post(reverse('superuser:staff_login'), {
            'action': 'send_otp',
            'identifier': 'staff1@example.com',
        })
        self.assertEqual(email_attempt.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

        username_attempt = self.client.post(reverse('superuser:staff_login'), {
            'action': 'send_otp',
            'identifier': 'staff1',
        })
        self.assertEqual(username_attempt.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

        # Denied when can_access_portal is False even with Employee ID (OTP not issued)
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

        # Staff cannot request OTP on Superuser login page even with Employee ID
        su_login_attempt = self.client.post(reverse('superuser:login'), {
            'action': 'send_otp',
            'employee_id': staff.employee_id,
        })
        self.assertEqual(su_login_attempt.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

        # Still blocked with Email ID & separate username even after portal access is enabled
        self.assertEqual(
            self.client.post(reverse('superuser:staff_login'), {
                'action': 'send_otp',
                'identifier': 'staff1@example.com',
            }).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(reverse('superuser:staff_login'), {
                'action': 'send_otp',
                'identifier': 'staff1',
            }).status_code,
            200,
        )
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
        # Login confirmation email sent to staff email with Employee ID
        self.assertEqual(mail.outbox[-1].to, ['staff1@example.com'])
        self.assertIn('Login Confirmation', mail.outbox[-1].subject)
        self.assertIn(staff.employee_id, mail.outbox[-1].body)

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

    def test_main_admin_cms_and_cto_technical_only_scope(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        superuser = User.objects.create_superuser(
            username='founder',
            email='founder@example.com',
            password=None,
        )
        cto_role = StaffRole.objects.create(
            name='Chief Technology Officer',
            slug='cto',
            department='tech',
            level=1,
            is_active=True,
        )
        cto_user = User.objects.create_user(
            username='cto1',
            email='cto@example.com',
            password=None,
        )
        cto = StaffMember.objects.create(
            user=cto_user,
            primary_role=cto_role,
            can_access_portal=True,
            access_permissions={'can_view_technical': True, 'can_view_tasks': True},
        )

        # CTO can only view technical & tasks, NOT branding CMS, settings, roles, billing, or libraries
        self.client.force_login(cto_user)
        self.assertEqual(self.client.get(reverse('superuser:technical_overview')).status_code, 200)
        self.assertEqual(self.client.get(reverse('superuser:tasks_list')).status_code, 200)
        self.assertRedirects(self.client.get(reverse('superuser:branding_cms')), reverse('superuser:dashboard'))
        self.assertRedirects(self.client.get(reverse('superuser:settings')), reverse('superuser:dashboard'))
        self.assertRedirects(self.client.get(reverse('superuser:roles_list')), reverse('superuser:dashboard'))
        self.assertRedirects(self.client.get(reverse('superuser:transactions_list')), reverse('superuser:dashboard'))
        self.assertRedirects(self.client.get(reverse('superuser:libraries_list')), reverse('superuser:dashboard'))

        # Main Admin (Superuser) has full access to update app name, version, logo, and section text
        self.client.force_login(superuser)
        self.assertEqual(self.client.get(reverse('superuser:branding_cms')).status_code, 200)

        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new('RGB', (4, 4), color='blue').save(buf, format='PNG')
        fake_png = SimpleUploadedFile('logo.png', buf.getvalue(), content_type='image/png')
        self.client.post(reverse('superuser:branding_cms'), {
            'cms_section': 'branding',
            'site_name': 'Granthika Pro',
            'site_tagline': 'Next-Gen Library Cloud',
            'company_name': 'Dooars Prajukti Pvt Ltd',
            'app_version': '2.4.0',
            'footer_login_label': 'Dooars-Granthika Login',
            'footer_description': 'Custom footer description.',
            'footer_credits': 'Dooars Prajukti Team',
            'site_logo': fake_png,
        })
        self.client.post(reverse('superuser:branding_cms'), {
            'cms_section': 'home',
            'hero_title': 'Custom Hero Heading',
            'hero_subtitle': 'Custom hero subtitle text.',
            'features_title': 'Custom Features Heading',
            'portals_title': 'Custom Portals Heading',
            'cta_title': 'Custom CTA Heading',
            'cta_subtitle': 'Custom CTA Subtitle',
            'cta_button_text': 'Join Today',
            'feature_icon_0': '🚀',
            'feature_title_0': 'Fast Launch',
            'feature_desc_0': 'Instant setup.',
        })

        self.client.logout()
        home_resp = self.client.get(reverse('home'))
        self.assertEqual(home_resp.status_code, 200)
        home_html = home_resp.content.decode('utf-8')
        self.assertIn('Granthika Pro', home_html)
        self.assertIn('v2.4.0', home_html)
        self.assertIn('Custom Hero Heading', home_html)
        self.assertIn('Custom CTA Heading', home_html)
        self.assertIn('Custom CTA Subtitle', home_html)
        self.assertIn('Fast Launch', home_html)
        self.assertIn(reverse('accounts:signin'), home_html)
        self.assertIn(reverse('accounts:admin_signin'), home_html)
        self.assertNotIn(reverse('accounts:signup'), home_html)

        admin_login_html = self.client.get(reverse('accounts:admin_signin')).content.decode('utf-8')
        self.assertIn(reverse('accounts:signup'), admin_login_html)

        logo_resp = self.client.get(reverse('site_logo'))
        self.assertEqual(logo_resp.status_code, 200)
        self.assertEqual(logo_resp['Content-Type'], 'image/png')
        self.assertTrue(logo_resp.content.startswith(b'\x89PNG'))

    def test_monthly_revenue_chart_requires_validated_transactions(self):
        from decimal import Decimal
        from accounts.models import Library
        from .models import BillingTransaction

        su = User.objects.create_superuser(username='rev_su', email='rev@example.com', password='!')
        self.client.force_login(su)

        # Empty DB -> no fake chart canvas rendered
        dash_empty = self.client.get(reverse('superuser:dashboard'))
        self.assertEqual(dash_empty.status_code, 200)
        empty_html = dash_empty.content.decode('utf-8')
        self.assertIn('No validated revenue transactions yet.', empty_html)
        self.assertNotIn('id="revenueChart"', empty_html)

        rep_empty = self.client.get(reverse('superuser:revenue_report'))
        self.assertEqual(rep_empty.status_code, 200)
        self.assertNotIn('id="revenueChart"', rep_empty.content.decode('utf-8'))

        # With a real PAID BillingTransaction -> validated chart canvas & data rendered
        lib_owner = User.objects.create_user(username='rev_lib', email='revlib@example.com', password='!')
        lib = Library.objects.create(
            user=lib_owner,
            library_name='Rev Test Library',
            institute_type='Institution',
            institute_email='revlib@example.com',
            address='Road 1',
        )
        BillingTransaction.objects.create(
            library=lib,
            plan_name='pro',
            library_name=lib.library_name,
            reference='TXN-REV-001',
            status=BillingTransaction.STATUS_PAID,
            amount=Decimal('1500.00'),
        )

        dash_real = self.client.get(reverse('superuser:dashboard'))
        self.assertEqual(dash_real.status_code, 200)
        real_html = dash_real.content.decode('utf-8')
        self.assertIn('id="revenueChart"', real_html)
        self.assertIn('1500.0', real_html)

        rep_real = self.client.get(reverse('superuser:revenue_report'))
        self.assertEqual(rep_real.status_code, 200)
        self.assertIn('id="revenueChart"', rep_real.content.decode('utf-8'))
        self.assertIn('1500.0', rep_real.content.decode('utf-8'))

    def test_default_blueprint_roles_seeded_and_custom_role_creation_works(self):
        from .models import StaffRole
        from .default_roles import DEFAULT_STAFF_ROLES, DEFAULT_STAFF_ROLE_SLUGS

        su = User.objects.create_superuser(username='roles_su', email='rolessu@example.com', password='!')
        self.client.force_login(su)

        # Migration 0005 seeds all 23 blueprint roles by default
        existing_slugs = set(StaffRole.objects.values_list('slug', flat=True))
        self.assertTrue(DEFAULT_STAFF_ROLE_SLUGS.issubset(existing_slugs))
        cto = StaffRole.objects.get(slug='chief-technology-officer-cto')
        self.assertEqual(cto.level, 1)
        self.assertEqual(cto.department, 'tech')
        self.assertTrue(cto.permissions.get('can_view_technical'))
        self.assertFalse(cto.permissions.get('can_view_billing'))

        intern = StaffRole.objects.get(slug='intern-trainee')
        self.assertEqual(intern.level, 4)
        self.assertTrue(intern.permissions.get('can_view_tasks'))
        self.assertFalse(intern.permissions.get('can_manage_plans'))

        # Can create a new custom role alongside defaults
        resp_create = self.client.post(reverse('superuser:role_create'), {
            'name': 'Compliance Auditor',
            'level': 2,
            'department': 'finance',
            'description': 'Custom audit role.',
            'is_active': 'on',
            'perm_can_view_billing': 'on',
            'perm_can_view_reports': 'on',
        })
        self.assertEqual(resp_create.status_code, 302)
        custom = StaffRole.objects.get(name='Compliance Auditor')
        self.assertTrue(custom.permissions.get('can_view_billing'))
        self.assertFalse(custom.permissions.get('can_manage_plans'))

        # Delete a default role and restore via Restore Default Roles without losing custom role
        cto.delete()
        resp_seed = self.client.post(reverse('superuser:roles_seed_defaults'))
        self.assertEqual(resp_seed.status_code, 302)
        self.assertTrue(StaffRole.objects.filter(slug='chief-technology-officer-cto').exists())
        self.assertTrue(StaffRole.objects.filter(name='Compliance Auditor').exists())

        # Empty table auto-seeds when roles_list is opened
        StaffRole.objects.all().delete()
        resp_list = self.client.get(reverse('superuser:roles_list'))
        self.assertEqual(resp_list.status_code, 200)
        self.assertEqual(StaffRole.objects.count(), len(DEFAULT_STAFF_ROLES))

    def test_founder_no_extra_account_cofounder_counted_and_staff_photo_id_proof(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        su = User.objects.create_superuser(username='main_ceo', email='ceo@example.com', password='!')
        self.client.force_login(su)

        # Load staff_add page (auto-seeds default roles; founder-main-admin excluded; no manual employee_id input)
        add_page = self.client.get(reverse('superuser:staff_add'))
        self.assertEqual(add_page.status_code, 200)
        self.assertNotIn('name="employee_id"', add_page.content.decode('utf-8'))
        assignable_slugs = {r.slug for r in add_page.context['assignable_roles']}
        self.assertNotIn(StaffMember.FOUNDER_ROLE_SLUG, assignable_slugs)
        self.assertIn(StaffMember.CO_FOUNDER_ROLE_SLUG, assignable_slugs)

        founder_role = StaffRole.objects.get(slug=StaffMember.FOUNDER_ROLE_SLUG)
        cofounder_role = StaffRole.objects.get(slug=StaffMember.CO_FOUNDER_ROLE_SLUG)

        # Attempting to create a separate StaffMember with founder-main-admin fails
        founder_attempt = self.client.post(reverse('superuser:staff_add'), {
            'first_name': 'Extra',
            'last_name': 'Founder',
            'username': 'extrafounder',
            'email': 'extra@example.com',
            'primary_role': founder_role.pk,
        })
        self.assertEqual(founder_attempt.status_code, 200)
        self.assertFalse(StaffMember.objects.filter(user__username='extrafounder').exists())

        # Adding Co-Founder / Director creates a counted StaffMember with Employee ID, photo & ID proof
        import io
        from PIL import Image
        pbuf = io.BytesIO()
        Image.new('RGB', (4, 4), color='green').save(pbuf, format='PNG')
        photo_upload = SimpleUploadedFile('photo.png', pbuf.getvalue(), content_type='image/png')
        id_upload = SimpleUploadedFile('pan_card.pdf', b'%PDF-1.4 sample', content_type='application/pdf')

        cf_resp = self.client.post(reverse('superuser:staff_add'), {
            'first_name': 'Co',
            'last_name': 'Founder',
            'employee_id': 'MANUAL-IGNORED',
            'email': 'cofounder@example.com',
            'primary_role': cofounder_role.pk,
            'can_access_portal': 'on',
            'perm_can_view_tasks': 'on',
            'id_proof_type': StaffMember.ID_PROOF_PAN,
            'id_proof_number': 'ABCDE1234F',
            'photo': photo_upload,
            'id_proof_file': id_upload,
        })
        cf = StaffMember.objects.get(user__email='cofounder@example.com')
        self.assertRedirects(cf_resp, reverse('superuser:staff_detail', args=[cf.pk]))
        self.assertRegex(cf.employee_id, r'^EMP-[0-9A-F]{6}$')
        self.assertNotEqual(cf.employee_id, 'MANUAL-IGNORED')
        self.assertEqual(cf.user.username, cf.employee_id)
        self.assertEqual(cf.primary_role.slug, StaffMember.CO_FOUNDER_ROLE_SLUG)
        self.assertTrue(cf.has_photo)
        self.assertTrue(cf.has_id_proof)
        self.assertEqual(cf.id_proof_number, 'ABCDE1234F')

        # Co-founder is counted in Staff Directory total alongside Main CEO banner
        list_resp = self.client.get(reverse('superuser:staff_list'))
        self.assertEqual(list_resp.status_code, 200)
        self.assertEqual(list_resp.context['total_staff'], 1)
        self.assertIn('main_ceo', list_resp.content.decode('utf-8'))
        self.assertIn(cf.employee_id, list_resp.content.decode('utf-8'))

        # Photo & ID Proof endpoints serve stored files cleanly
        p_resp = self.client.get(reverse('superuser:staff_photo', args=[cf.pk]))
        self.assertEqual(p_resp.status_code, 200)
        self.assertTrue(p_resp.content.startswith(b'\x89PNG'))

        id_resp = self.client.get(reverse('superuser:staff_id_proof', args=[cf.pk]))
        self.assertEqual(id_resp.status_code, 200)
        self.assertEqual(id_resp['Content-Type'], 'application/pdf')
        self.assertTrue(id_resp.content.startswith(b'%PDF-1.4'))
