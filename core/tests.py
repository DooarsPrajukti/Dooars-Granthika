import io
import zipfile
from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Library
from books.models import Book
from books.services import create_book_copies
from core.gdrive_backup import (
    get_target_drive_folder_name,
    is_drive_backup_eligible,
    sync_user_backup_to_drive,
)
from core.models import GoogleDriveBackupConnection
from members.models import Member
from portal.services import provision_portal_account
from transactions.models import Transaction

User = get_user_model()


class GoogleDriveBackupTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="drv_admin", email="admin.drive@example.com", password="secret"
        )
        self.library = Library.objects.create(
            user=self.admin,
            library_name="Dooars College Library",
            institute_name="Dooars College",
            institute_type="Institution",
            institute_email="lib.drive@example.com",
            address="Main Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.library.rules.is_setup_complete = True
        self.library.rules.save()

        self.teacher = Member.objects.create(
            owner=self.admin,
            role="teacher",
            member_id="DGDOOTC12260001",
            first_name="Ashim",
            last_name="Bakshi",
            email="ashim.drive@example.com",
            phone="9876543210",
            date_of_birth=date(1985, 2, 10),
            gender="M",
            clearance_status="cleared",
        )
        self.t_user, self.t_pw, _ = provision_portal_account(
            self.teacher, library=self.library, send_email=False
        )

        self.superuser = User.objects.create_superuser(
            username="root_su", email="su@example.com", password="secret"
        )

        self.book = Book.objects.create(
            owner=self.admin,
            isbn="9780132350884",
            title="Clean Code",
            author="Robert C. Martin",
            total_copies=1,
            available_copies=1,
        )
        copies = create_book_copies(self.book, "DOO", 1)
        Transaction.objects.create(
            library=self.library,
            member=self.teacher,
            book=self.book,
            book_copy=copies[0],
            issue_date=date.today(),
            due_date=date.today() + timedelta(days=14),
            status=Transaction.STATUS_ISSUED,
        )

    def test_eligibility_and_folder_naming(self):
        self.assertTrue(is_drive_backup_eligible(self.admin))
        self.assertTrue(is_drive_backup_eligible(self.t_user))
        self.assertFalse(is_drive_backup_eligible(self.superuser))

        self.assertEqual(
            get_target_drive_folder_name(self.admin),
            "Dooars-Granthika - Dooars College Library",
        )
        self.assertEqual(
            get_target_drive_folder_name(self.t_user),
            "Dooars-Granthika - Ashim Bakshi (DGDOOTC12260001)",
        )

        # Superuser cannot access Google Drive backup routes
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse("gdrive_download_zip"))
        self.assertRedirects(resp, reverse("superuser:dashboard"))

    def test_token_encryption_and_zip_contents_admin_and_member(self):
        conn = GoogleDriveBackupConnection.objects.create(user=self.admin)
        conn.access_token = "plain-access-123"
        conn.refresh_token = "plain-refresh-456"
        conn.save()
        conn.refresh_from_db()
        self.assertNotIn("plain-access-123", conn._access_token_enc)
        self.assertNotIn("plain-refresh-456", conn._refresh_token_enc)
        self.assertEqual(conn.access_token, "plain-access-123")
        self.assertEqual(conn.refresh_token, "plain-refresh-456")

        # Admin ZIP download
        self.client.force_login(self.admin)
        adm_zip_resp = self.client.get(reverse("gdrive_download_zip"))
        self.assertEqual(adm_zip_resp.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(adm_zip_resp.content)) as zf:
            names = set(zf.namelist())
            self.assertIn("library_profile.json", names)
            self.assertIn("books_catalog.csv", names)
            self.assertIn("members_directory.csv", names)
            self.assertIn("transactions_history.csv", names)
            self.assertIn("finance_ledger.csv", names)
            self.assertIn("registrations_and_applications.json", names)
            self.assertIn("Clean Code", zf.read("books_catalog.csv").decode("utf-8-sig"))

        # Teacher ZIP download (includes registration, transactions, ID card, clearance cert)
        self.client.login(username=self.t_user.username, password=self.t_pw)
        mem_zip_resp = self.client.get(reverse("gdrive_download_zip"))
        self.assertEqual(mem_zip_resp.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(mem_zip_resp.content)) as zf:
            names = set(zf.namelist())
            self.assertIn("registration_profile.json", names)
            self.assertIn("transactions_and_loans.csv", names)
            self.assertIn("fines_and_payments.csv", names)
            self.assertIn("library_id_card.png", names)
            self.assertTrue(zf.read("library_id_card.png").startswith(b"\x89PNG"))
            self.assertIn("clearance_certificate.pdf", names)
            self.assertIn("Clean Code", zf.read("transactions_and_loans.csv").decode("utf-8-sig"))

    @override_settings(
        GOOGLE_OAUTH_CLIENT_ID="test-client-id",
        GOOGLE_OAUTH_CLIENT_SECRET="test-client-secret",
    )
    def test_oauth_connect_callback_sync_toggle_and_command(self):
        uploaded_files = []

        class _FakeResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload
                self.ok = 200 <= status_code < 300

            def json(self):
                return self._payload

            def raise_for_status(self):
                if not self.ok:
                    raise RuntimeError(f"HTTP {self.status_code}")

        def fake_post(url, **kwargs):
            if "oauth2.googleapis.com/token" in url:
                return _FakeResp(200, {
                    "access_token": "tok_abc",
                    "refresh_token": "ref_xyz",
                    "expires_in": 3600,
                })
            if "drive/v3/files" in url and "upload/drive" not in url:
                # Folder creation
                return _FakeResp(200, {"id": "folder_001", "name": kwargs["json"]["name"]})
            if "upload/drive/v3/files" in url:
                uploaded_files.append(url)
                return _FakeResp(200, {"id": f"file_{len(uploaded_files)}"})
            return _FakeResp(404, {})

        def fake_get(url, **kwargs):
            if "userinfo" in url:
                return _FakeResp(200, {"email": "ashim.gmail@gmail.com"})
            if "drive/v3/files/folder_001" in url:
                return _FakeResp(200, {"id": "folder_001", "name": "Dooars-Granthika - Ashim Bakshi (DGDOOTC12260001)", "trashed": False})
            if "drive/v3/files" in url:
                return _FakeResp(200, {"files": []})
            return _FakeResp(404, {})

        self.client.login(username=self.t_user.username, password=self.t_pw)
        page_resp = self.client.get(reverse("portal:drive_backup"))
        self.assertContains(page_resp, "Dooars-Granthika - Ashim Bakshi (DGDOOTC12260001)")

        conn_resp = self.client.get(reverse("gdrive_connect"))
        self.assertEqual(conn_resp.status_code, 302)
        self.assertIn("accounts.google.com/o/oauth2/v2/auth", conn_resp["Location"])
        state = self.client.session["gdrive_oauth_state"]

        with patch("core.gdrive_backup.requests.post", side_effect=fake_post), \
             patch("core.gdrive_backup.requests.get", side_effect=fake_get):
            cb_resp = self.client.get(
                reverse("gdrive_callback"),
                {"code": "auth_code_1", "state": state},
            )
            self.assertRedirects(cb_resp, reverse("portal:drive_backup"))

            conn = GoogleDriveBackupConnection.objects.get(user=self.t_user)
            self.assertEqual(conn.google_email, "ashim.gmail@gmail.com")
            self.assertEqual(conn.drive_folder_id, "folder_001")
            self.assertEqual(conn.last_sync_status, GoogleDriveBackupConnection.SYNC_SUCCESS)
            self.assertGreaterEqual(len(uploaded_files), 6)

            # Management command syncs connected accounts
            call_command("sync_google_drive_backups")

        # Toggle auto-sync and disconnect
        self.client.post(reverse("gdrive_toggle_auto"))
        conn.refresh_from_db()
        self.assertFalse(conn.auto_sync_enabled)

        self.client.post(reverse("gdrive_disconnect"))
        self.assertFalse(GoogleDriveBackupConnection.objects.filter(user=self.t_user).exists())
