import re
from datetime import datetime, timezone
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from accounts.models import Library
from .models import Payment
from .receipt_pdf import build_payment_receipt_pdf


class PaymentReceiptPdfTests(SimpleTestCase):
    def test_receipt_pdf_is_valid_and_remains_one_page_with_long_breakdown(self):
        payment = SimpleNamespace(
            pk=42,
            amount="12345.60",
            receipt_number="RCT-DG-DOO-12345678",
            gateway_payment_id="",
            transaction_date=datetime(2026, 12, 23, 10, 30, tzinfo=timezone.utc),
            status="success",
            method="cash",
            member_name="Anita Das",
            member_id_snapshot="DGDOOST12260001",
            book_title="A book title that may be long enough to wrap neatly in the receipt layout",
            transaction_id_snapshot="DGDOOTR123456",
            fine_id_snapshot="DGDOOFN123456",
            collected_by="Library Admin",
            get_status_display=lambda: "Success",
            get_method_display=lambda: "Cash",
        )
        library = SimpleNamespace(library_name="Dooars Granthika Library", library_logo=None)
        fines = [
            SimpleNamespace(
                fine_type="late",
                amount="25.00",
                book_title=f"Long fine breakdown title {index} " + ("Research reference " * 7),
                transaction=None,
                get_fine_type_display=lambda: "Late return fine",
            )
            for index in range(18)
        ]

        pdf_bytes = build_payment_receipt_pdf(payment=payment, library=library, fines=fines)

        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertEqual(len(re.findall(rb"/Type\s*/Page\b", pdf_bytes)), 1)


class PaymentReceiptDownloadViewTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.admin = user_model.objects.create_user("receipt_admin", password="test-pass")
        self.other_admin = user_model.objects.create_user("other_receipt_admin", password="test-pass")
        self.library = Library.objects.create(
            user=self.admin,
            library_name="Dooars College Library",
            institute_name="Dooars College",
            institute_type="Institution",
            institute_email="receipt-library@example.test",
            address="Main Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        Library.objects.create(
            user=self.other_admin,
            library_name="Other Library",
            institute_name="Other Institute",
            institute_type="Institution",
            institute_email="other-receipt@example.test",
            address="Other Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.payment = Payment.objects.create(
            library=self.library,
            amount="125.50",
            method=Payment.METHOD_CASH,
            status=Payment.STATUS_SUCCESS,
            receipt_number="RCT-DG-DOO-87654321",
            member_name="Rina Das",
            member_id_snapshot="DGDOOST12260002",
            book_title="Library book",
        )

    def test_download_returns_pdf_and_is_library_scoped(self):
        self.client.force_login(self.admin)
        response = self.client.get(
            reverse("finance:payment_receipt", args=[self.payment.pk]),
            {"download": "1"},
            secure=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("attachment;", response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"%PDF-"))

        self.client.force_login(self.other_admin)
        isolated = self.client.get(
            reverse("finance:payment_receipt", args=[self.payment.pk]),
            {"download": "1"},
            secure=True,
        )
        self.assertEqual(isolated.status_code, 404)

    def test_print_preview_hides_admin_topbar_search_logo_and_sidebar(self):
        from pathlib import Path
        from django.conf import settings

        self.client.force_login(self.admin)
        response = self.client.get(
            reverse("finance:payment_receipt", args=[self.payment.pk]),
            secure=True,
        )
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn('class="pr-receipt"', html)
        self.assertIn("#dgGlobalTopbar", html)
        self.assertIn(".dg-topbar", html)

        base_dir = Path(settings.BASE_DIR)
        for css_rel in ("static/css/finance/payment_receipt.css", "static/css/dashboard_base.css"):
            css_text = (base_dir / css_rel).read_text(encoding="utf-8")
            print_section = css_text.split("@media print", 1)[1]
            self.assertIn("#dgGlobalTopbar", print_section)
            self.assertIn(".dg-topbar", print_section)
            self.assertIn("#dg-site-notif-live", print_section)
            self.assertIn(".sidebar", print_section)


class VendorModalAndFinanceUiTests(TestCase):
    def setUp(self):
        from .models import Vendor

        self.Vendor = Vendor
        user_model = get_user_model()
        self.admin = user_model.objects.create_user("vendor_admin", password="test-pass")
        self.library = Library.objects.create(
            user=self.admin,
            library_name="Dooars Finance Library",
            institute_name="Dooars Finance Institute",
            institute_type="Institution",
            institute_email="finlib@example.test",
            address="Station Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        self.client.force_login(self.admin)

    def test_vendor_list_uses_modal_address_and_required_fields(self):
        res = self.client.get(reverse("finance:vendor_list"), secure=True)
        self.assertEqual(res.status_code, 200)
        html = res.content.decode("utf-8")
        self.assertIn('id="vendorModal"', html)
        self.assertIn('id="openVendorModalBtn"', html)
        self.assertIn('Save Vendor', html)
        self.assertIn('Vendor Name', html)
        self.assertIn('Phone Number', html)
        self.assertIn('Email Address', html)
        self.assertIn('GST Number (GSTIN)', html)
        self.assertIn('Address', html)
        self.assertIn('Purchases', html)
        self.assertNotIn("Contact Person", html)

    def test_vendor_modal_validation_keeps_popup_open_and_saves_when_valid(self):
        bad_res = self.client.post(
            reverse("finance:vendor_list"),
            data={
                "name": "Dooars Books",
                "phone": "9800000001",
                "email": "orders@dooarsbooks.test",
                "gstin": "",
                "address": "",
            },
            secure=True,
        )
        self.assertEqual(bad_res.status_code, 200)
        self.assertIn("fin-modal-backdrop is-open", bad_res.content.decode("utf-8"))
        self.assertEqual(self.Vendor.objects.filter(library=self.library).count(), 0)

        ok_res = self.client.post(
            reverse("finance:vendor_list"),
            data={
                "name": "Dooars Books",
                "phone": "9800000001",
                "email": "orders@dooarsbooks.test",
                "gstin": "19aabcu9603r1zm",
                "address": "Court More, Alipurduar 736121",
                "notes": "20% library discount",
            },
            secure=True,
        )
        self.assertRedirects(ok_res, reverse("finance:vendor_list"), fetch_redirect_response=False)
        vendor = self.Vendor.objects.get(library=self.library, name="Dooars Books")
        self.assertEqual(vendor.gstin, "19AABCU9603R1ZM")
        self.assertEqual(vendor.address, "Court More, Alipurduar 736121")
        self.assertEqual(vendor.contact_person, "")

        edit_res = self.client.post(
            reverse("finance:vendor_list"),
            data={
                "vendor_id": str(vendor.pk),
                "name": "Dooars Academic Books",
                "phone": "9800000002",
                "email": "billing@dooarsbooks.test",
                "gstin": "19AABCU9603R1ZN",
                "address": "BF Road, Alipurduar",
            },
            secure=True,
        )
        self.assertRedirects(edit_res, reverse("finance:vendor_list"), fetch_redirect_response=False)
        vendor.refresh_from_db()
        self.assertEqual(vendor.name, "Dooars Academic Books")
        self.assertEqual(self.Vendor.objects.filter(library=self.library).count(), 1)

    def test_finance_pages_render_with_consistent_assets(self):
        for route_name in (
            "finance:overview",
            "finance:process_payment",
            "finance:income_list",
            "finance:expense_list",
            "finance:add_expense",
            "finance:vendor_list",
            "finance:purchase_list",
            "finance:daily_collection",
            "finance:cash_book",
            "finance:profit_loss",
            "finance:audit_log",
        ):
            res = self.client.get(reverse(route_name), secure=True)
            self.assertEqual(res.status_code, 200, msg=f"Failed rendering {route_name}")
            html = res.content.decode("utf-8")
            self.assertTrue(
                "?v=20261226g" in html or "?v=20261226h" in html,
                msg=f"Missing versioned CSS on {route_name}",
            )

    def test_member_photo_renders_in_audit_income_daily_and_process_payment_search_btn(self):
        from datetime import date
        from members.models import Member

        member = Member.objects.create(
            owner=self.admin,
            first_name="Kunal",
            last_name="Das",
            date_of_birth=date(2001, 1, 1),
            email="kunal@example.test",
            phone="9800000099",
            status="active",
            role="general",
            photo=b"\x89PNG\r\n\x1a\nfake",
            photo_mime_type="image/png",
        )
        Payment.objects.create(
            library=self.library,
            amount="75.00",
            method=Payment.METHOD_CASH,
            status=Payment.STATUS_SUCCESS,
            receipt_number="RCT-PHOTO-001",
            member_name="Kunal Das",
            member_id_snapshot=member.member_id,
            book_title="Testing Visual Avatars",
        )
        photo_url = reverse("members:member_photo", args=[member.pk])

        for route_name in (
            "finance:audit_log",
            "finance:income_list",
            "finance:daily_collection",
        ):
            res = self.client.get(reverse(route_name), secure=True)
            self.assertEqual(res.status_code, 200)
            self.assertIn(photo_url, res.content.decode("utf-8"), msg=f"Missing member photo URL on {route_name}")

        pp_res = self.client.get(reverse("finance:process_payment"), secure=True)
        self.assertEqual(pp_res.status_code, 200)
        pp_html = pp_res.content.decode("utf-8")
        self.assertIn('id="pp-member-search-btn"', pp_html)
        self.assertIn('class="pp-btn pp-btn--primary"', pp_html)
        self.assertIn('name="member_id" class="pp-input" required', pp_html)


class ExpenseDeletionApprovalWorkflowTests(TestCase):
    def setUp(self):
        from datetime import date
        from core.models import SiteSettings
        from .models import Expense

        self.Expense = Expense
        user_model = get_user_model()
        self.lib_admin = user_model.objects.create_user(
            "exp_lib_admin", email="libadmin@example.test", password="test-pass"
        )
        self.superuser = user_model.objects.create_superuser(
            "company_owner", email="company@example.test", password="test-pass"
        )
        self.library = Library.objects.create(
            user=self.lib_admin,
            library_name="Buxa Community Library",
            institute_name="Buxa Society",
            institute_type="public_library",
            institute_email="buxalib@example.test",
            address="Buxa Road",
            district="Alipurduar",
            state="WB",
            country="India",
        )
        site = SiteSettings.get_solo()
        site.company_name = "Dooars Prajukti"
        site.support_email = "support@dooars.test"
        site.support_phone = "+91-9900112233"
        site.save()

        self.expense = Expense.objects.create(
            library=self.library,
            date=date(2026, 12, 26),
            description="Duplicate printer cartridge bill",
            category=Expense.CATEGORY_STATIONERY,
            amount="450.00",
            recorded_by="exp_lib_admin",
        )

    def test_written_reason_and_company_approval_required_before_expense_deletion(self):
        from .models import ExpenseDeletionRequest

        self.client.force_login(self.lib_admin)

        # Expense list displays Company contact details and written-reason deletion modal
        list_res = self.client.get(reverse("finance:expense_list"), secure=True)
        self.assertEqual(list_res.status_code, 200)
        list_html = list_res.content.decode("utf-8")
        self.assertIn('id="expenseDeleteModal"', list_html)
        self.assertIn("support@dooars.test", list_html)
        self.assertIn("+91-9900112233", list_html)

        # 1. Empty reason cannot delete or create request
        empty_res = self.client.post(
            reverse("finance:delete_expense", args=[self.expense.pk]),
            data={"reason": "   "},
            secure=True,
        )
        self.assertRedirects(empty_res, reverse("finance:expense_list"), fetch_redirect_response=False)
        self.assertTrue(self.Expense.objects.filter(pk=self.expense.pk).exists())
        self.assertEqual(ExpenseDeletionRequest.objects.count(), 0)

        # 2. Written reason creates pending request for Company review, keeps expense intact
        req_res = self.client.post(
            reverse("finance:delete_expense", args=[self.expense.pk]),
            data={"reason": "Entered same stationery bill twice by mistake."},
            secure=True,
        )
        self.assertRedirects(req_res, reverse("finance:expense_list"), fetch_redirect_response=False)
        self.assertTrue(self.Expense.objects.filter(pk=self.expense.pk).exists())
        del_req = ExpenseDeletionRequest.objects.get(library=self.library, expense=self.expense)
        self.assertEqual(del_req.status, ExpenseDeletionRequest.STATUS_PENDING)
        self.assertEqual(del_req.reason, "Entered same stationery bill twice by mistake.")

        # Library admin cannot access Company review queue or approve own request
        forbidden = self.client.get(reverse("superuser:expense_deletion_requests"), secure=True)
        self.assertNotEqual(forbidden.status_code, 200)

        # 3. Company rejects once -> expense remains; second request gets approved & deleted
        self.client.force_login(self.superuser)
        q_res = self.client.get(reverse("superuser:expense_deletion_requests"), secure=True)
        self.assertEqual(q_res.status_code, 200)
        self.assertIn("Entered same stationery bill twice by mistake.", q_res.content.decode("utf-8"))

        notif_res = self.client.get(reverse("superuser:notifications_feed"), secure=True)
        self.assertEqual(notif_res.status_code, 200)
        self.assertIn("Expense deletion request", notif_res.content.decode("utf-8"))

        rej_res = self.client.post(
            reverse("superuser:expense_deletion_action", args=[del_req.pk]),
            data={"action": "reject", "company_remarks": "Need bill number first"},
            secure=True,
        )
        self.assertRedirects(rej_res, reverse("superuser:expense_deletion_requests"), fetch_redirect_response=False)
        del_req.refresh_from_db()
        self.assertEqual(del_req.status, ExpenseDeletionRequest.STATUS_REJECTED)
        self.assertTrue(self.Expense.objects.filter(pk=self.expense.pk).exists())

        # Library resubmits with complete written reason
        self.client.force_login(self.lib_admin)
        self.client.post(
            reverse("finance:delete_expense", args=[self.expense.pk]),
            data={"reason": "Invoice #442 duplicate entry verified with accounts."},
            secure=True,
        )
        del_req2 = ExpenseDeletionRequest.objects.get(
            library=self.library,
            expense=self.expense,
            status=ExpenseDeletionRequest.STATUS_PENDING,
        )

        # Company approves -> Expense permanently deleted, snapshot preserved
        self.client.force_login(self.superuser)
        app_res = self.client.post(
            reverse("superuser:expense_deletion_action", args=[del_req2.pk]),
            data={"action": "approve", "company_remarks": "Verified via call with library admin"},
            secure=True,
        )
        self.assertRedirects(app_res, reverse("superuser:expense_deletion_requests"), fetch_redirect_response=False)
        del_req2.refresh_from_db()
        self.assertEqual(del_req2.status, ExpenseDeletionRequest.STATUS_APPROVED)
        self.assertIsNone(del_req2.expense)
        self.assertEqual(del_req2.expense_description, "Duplicate printer cartridge bill")
        self.assertFalse(self.Expense.objects.filter(pk=self.expense.pk).exists())
