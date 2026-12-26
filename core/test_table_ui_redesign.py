"""Verification tests for Dooars Granthika table UI visibility, contrast, and layout."""

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from accounts.models import Library, LibraryRuleSettings
from books.models import Book, Category
from finance.models import Expense, Fine
from members.models import Member, MemberRegistrationRequest
from portal.services import provision_portal_account
from subscriptions.models import Plan, Subscription
from transactions.models import Transaction


class TableUIRedesignTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="tableadmin", password="pw", email="tableadmin@example.com"
        )
        self.library = Library.objects.create(
            user=self.user,
            library_name="Central Table Library",
            institute_name="Central Institute",
            institute_type="government_rural",
            institute_email="tableadmin@example.com",
            phone_number="+919876543210",
            address="12 Main Road",
            district="Alipurduar",
            state="West Bengal",
            country="India",
        )
        self.plan = Plan.objects.create(
            name="Pro",
            slug="pro-table-test",
            tier="pro",
            price=Decimal("499.00"),
            is_free=False,
            is_active=True,
            is_draft=False,
            duration_days=30,
            max_members=500,
            max_books=2000,
            max_book_copies=5000,
            allow_member_portal=True,
            allow_student_portal=True,
            allow_teacher_portal=True,
        )
        sub = Subscription.objects.create(
            library=self.library,
            plan=self.plan,
            status=Subscription.STATUS_ACTIVE,
            start_date=date.today() - timedelta(days=5),
            expiry_date=date.today() + timedelta(days=25),
        )
        sub.activate(self.plan)
        LibraryRuleSettings.objects.update_or_create(
            library=self.library, defaults={"is_setup_complete": True}
        )

        self.category = Category.objects.create(owner=self.user, name="Science")
        self.book = Book.objects.create(
            owner=self.user,
            title="Unified Table Systems",
            author="A. Author",
            isbn="9780123456789",
            category=self.category,
            total_copies=2,
            available_copies=2,
        )
        self.member = Member.objects.create(
            owner=self.user,
            first_name="Mira",
            last_name="Sen",
            date_of_birth=date(2000, 5, 10),
            email="member@example.com",
            phone="9876543211",
            status="active",
            role="general",
        )
        self.member_user, self.member_pw, _ = provision_portal_account(
            self.member, library=self.library, send_email=False
        )
        self.portal_member = Member.objects.create(
            owner=self.user,
            first_name="Portal",
            last_name="User",
            date_of_birth=date(2001, 6, 15),
            email="portaluser@example.com",
            phone="9876543219",
            status="active",
            role="general",
        )
        self.portal_user, self.portal_pw, _ = provision_portal_account(
            self.portal_member, library=self.library, send_email=False
        )
        self.txn = Transaction.objects.create(
            library=self.library,
            member=self.member,
            book=self.book,
            issue_date=date.today() - timedelta(days=10),
            due_date=date.today() - timedelta(days=3),
            status=Transaction.STATUS_OVERDUE,
        )
        Fine.objects.create(
            library=self.library,
            transaction=self.txn,
            fine_type=Fine.TYPE_OVERDUE,
            amount=Decimal("30.00"),
            status=Fine.STATUS_UNPAID,
            member_name=self.member.full_name,
            member_id_snapshot=self.member.member_id,
            book_title=self.book.title,
        )
        Member.objects.filter(pk=self.member.pk).update(status="active")
        self.member.refresh_from_db()
        Expense.objects.create(
            library=self.library,
            description="Shelf maintenance",
            amount=Decimal("150.00"),
            date=date.today(),
        )
        MemberRegistrationRequest.objects.create(
            library=self.library,
            first_name="Rohan",
            last_name="Roy",
            date_of_birth=date(2001, 2, 14),
            email="rohan@example.com",
            phone="9876543212",
            fee_amount=Decimal("100.00"),
        )
        self.client.force_login(self.user)

    def test_stylesheets_enforce_cyan_sidebar_white_content_and_high_contrast_tables(self):
        base_dir = Path(settings.BASE_DIR)
        tables_css = (base_dir / "static/css/components/tables.css").read_text(encoding="utf-8")
        tokens_css = (base_dir / "static/css/design_tokens.css").read_text(encoding="utf-8")
        admin_css = (base_dir / "static/css/admin_design.css").read_text(encoding="utf-8")
        responsive_css = (base_dir / "static/css/responsive.css").read_text(encoding="utf-8")
        txn_css = (base_dir / "static/css/transactions/transaction_list.css").read_text(encoding="utf-8")

        self.assertIn("--dg-table-header-bg: #E4F4FC;", tables_css)
        self.assertIn("--dg-table-header-text: #263445;", tables_css)
        self.assertIn("--sidebar-bg: #F8F5EF;", tokens_css)
        self.assertIn("--sidebar-active: #009EAE;", tokens_css)
        self.assertNotIn("linear-gradient(112deg, #101f37", admin_css)
        self.assertIn("color: #1E293B !important;", responsive_css)
        self.assertNotIn("background: #f8fafc !important", txn_css)

    def test_module_pages_with_tables_render_with_unified_table_css(self):
        urls = [
            reverse("dashboard:admin_dashboard"),
            reverse("books:book_list"),
            reverse("books:acquisition_requests"),
            reverse("books:stock_audit_list"),
            reverse("members:members_list"),
            reverse("members:member_detail", args=[self.member.pk]),
            reverse("members:member_registrations"),
            reverse("members:member_applications"),
            reverse("members:department_list"),
            reverse("transactions:transaction_list"),
            reverse("transactions:fine_list"),
            reverse("transactions:overdue_list"),
            reverse("transactions:missing_books"),
            reverse("transactions:transaction_detail", args=[self.txn.pk]),
            reverse("dashboard:notifications"),
            reverse("reports:overview"),
            reverse("reports:books"),
            reverse("reports:members"),
            reverse("reports:fines"),
            reverse("reports:inventory"),
            reverse("reports:overdue"),
            reverse("reports:transactions"),
            reverse("finance:income_list"),
            reverse("finance:expense_list"),
            reverse("finance:audit_log"),
            reverse("finance:cash_book"),
            reverse("finance:daily_collection"),
            reverse("finance:purchase_list"),
            reverse("finance:vendor_list"),
            reverse("subscriptions:my_subscription"),
            reverse("accounts:settings"),
        ]
        for url in urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Unexpected status on {url}")
            html = resp.content.decode("utf-8")
            self.assertIn("components/tables.css", html, f"Missing unified tables.css on {url}")

        # Portal views also load unified tables.css & render tables cleanly
        self.portal_member.refresh_from_db()
        self.assertIsNotNone(self.portal_user, "provision_portal_account returned None user")
        self.assertEqual(self.portal_member.status, "active")
        self.client.logout()
        self.assertTrue(self.client.login(username=self.portal_user.username, password=self.portal_pw))
        for portal_url in [
            reverse("portal:member_dashboard"),
            reverse("portal:member_loans"),
            reverse("portal:my_fines"),
            reverse("portal:book_requests"),
            reverse("portal:clearance_request"),
        ]:
            resp = self.client.get(portal_url)
            self.assertEqual(
                resp.status_code,
                200,
                f"Unexpected status {resp.status_code} (-> {resp.get('Location', '')}) on {portal_url}",
            )
            self.assertIn("components/tables.css", resp.content.decode("utf-8"))

        # Superuser table views load unified tables.css too
        su = User.objects.create_superuser(username="su_table", password="pw", email="su@example.com")
        self.client.logout()
        self.assertTrue(self.client.login(username="su_table", password="pw"))
        for su_url in [
            reverse("superuser:dashboard"),
            reverse("superuser:libraries_list"),
            reverse("superuser:plans_list"),
            reverse("superuser:transactions_list"),
        ]:
            resp = self.client.get(su_url)
            self.assertEqual(resp.status_code, 200, f"Unexpected status on {su_url}")
            self.assertIn("components/tables.css", resp.content.decode("utf-8"))

    def test_topbar_logo_and_sidebar_submenus_across_non_dashboard_pages(self):
        self.library.library_logo = b"fake-png-logo-bytes"
        self.library.library_logo_mime = "image/png"
        self.library.save(update_fields=["library_logo", "library_logo_mime"])

        for url in [
            reverse("books:book_list"),
            reverse("members:members_list"),
            reverse("transactions:transaction_list"),
            reverse("reports:overview"),
            reverse("finance:overview"),
        ]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Unexpected status on {url}")
            html = resp.content.decode("utf-8")
            self.assertIn("data:image/png;base64,", html, f"Missing library logo in topbar on {url}")
            for submenu_id in (
                "booksSubmenu",
                "membersSubmenu",
                "registrationsSubmenu",
                "transactionsSubmenu",
                "reportsSubmenu",
                "financeSubmenu",
            ):
                self.assertIn(submenu_id, html, f"Missing {submenu_id} on {url}")

            sidebar_section = html.split("</nav>", 1)[0]
            self.assertNotIn('href="' + reverse("subscriptions:my_subscription") + '"', sidebar_section)
            self.assertNotIn('href="' + reverse("accounts:settings") + '"', sidebar_section)
            self.assertNotIn('action="' + reverse("accounts:signout") + '"', sidebar_section)

    def test_book_create_cover_upload_and_modern_layout(self):
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        get_resp = self.client.get(reverse("books:book_create"))
        self.assertEqual(get_resp.status_code, 200)
        get_html = get_resp.content.decode("utf-8")
        self.assertIn("book-form-layout", get_html)
        self.assertIn("cover-studio-card", get_html)
        self.assertIn('id="id_cover_image"', get_html)
        self.assertIn('id="coverPreviewImg"', get_html)

        book_form_js = (Path(settings.BASE_DIR) / "static/js/books/book_form.js").read_text(encoding="utf-8")
        self.assertIn("applyCoverFile", book_form_js)
        self.assertIn("coverPreviewImg", book_form_js)

        buf = io.BytesIO()
        Image.new("RGB", (60, 80), color=(0, 158, 174)).save(buf, format="PNG")
        valid_png = SimpleUploadedFile("physics.png", buf.getvalue(), content_type="image/png")

        post_resp = self.client.post(
            reverse("books:book_create"),
            {
                "form_type": "manual",
                "title": "Modern Physics",
                "author": "P. Das",
                "isbn": "978-9-9999-0001-1",
                "category": str(self.category.pk),
                "publisher": "Arihant",
                "publication_year": "2016",
                "shelf_location": "A-2",
                "total_copies": "3",
                "price": "249.00",
                "cover_image": valid_png,
            },
        )
        self.assertEqual(post_resp.status_code, 302)
        created_book = Book.objects.get(owner=self.user, isbn="978-9-9999-0001-1")
        self.assertTrue(bool(created_book.cover_image))
        self.assertEqual(created_book.cover_mime_type, "image/png")

        cover_resp = self.client.get(reverse("books:book_cover", args=[created_book.pk]))
        self.assertEqual(cover_resp.status_code, 200)
        self.assertEqual(cover_resp["Content-Type"], "image/png")

        bad_file = SimpleUploadedFile("bad.txt", b"not-an-image", content_type="text/plain")
        bad_resp = self.client.post(
            reverse("books:book_create"),
            {
                "form_type": "manual",
                "title": "Invalid Cover Book",
                "author": "Tester",
                "isbn": "978-9-9999-0002-8",
                "category": str(self.category.pk),
                "publisher": "Test Pub",
                "publication_year": "2020",
                "shelf_location": "B-1",
                "total_copies": "1",
                "price": "199.00",
                "cover_image": bad_file,
            },
        )
        self.assertEqual(bad_resp.status_code, 200)
        self.assertIn('id="coverErrorBox"', bad_resp.content.decode("utf-8"))
        self.assertIn("Uploaded file is not a valid image.", bad_resp.content.decode("utf-8"))

        # Inline "+ Or create a new category" option inside Category select
        self.assertIn('value="__new__"', get_html)
        self.assertIn("Or create a new category", get_html)

        new_cat_resp = self.client.post(
            reverse("books:book_create"),
            {
                "form_type": "manual",
                "title": "Astrophysics 101",
                "author": "S. Bose",
                "isbn": "978-9-9999-0003-5",
                "category": "__new__",
                "new_category": "Astrophysics",
                "publisher": "Oxford Press",
                "publication_year": "2024",
                "shelf_location": "C-4",
                "total_copies": "2",
                "price": "350.00",
            },
        )
        self.assertEqual(new_cat_resp.status_code, 302)
        astro_book = Book.objects.get(owner=self.user, isbn="978-9-9999-0003-5")
        self.assertEqual(astro_book.category.name, "Astrophysics")

        empty_new_cat_resp = self.client.post(
            reverse("books:book_create"),
            {
                "form_type": "manual",
                "title": "Missing New Category Name",
                "author": "Tester",
                "isbn": "978-9-9999-0004-2",
                "category": "__new__",
                "new_category": "",
                "publisher": "Oxford Press",
                "publication_year": "2024",
                "shelf_location": "C-5",
                "total_copies": "1",
                "price": "150.00",
            },
        )
        self.assertEqual(empty_new_cat_resp.status_code, 200)
        self.assertIn("Please enter a name for the new category.", empty_new_cat_resp.content.decode("utf-8"))

        missing_required_resp = self.client.post(
            reverse("books:book_create"),
            {
                "form_type": "manual",
                "title": "Incomplete Book",
                "author": "Tester",
                "isbn": "978-9-9999-0005-9",
                "category": str(self.category.pk),
                "total_copies": "1",
                "price": "150.00",
            },
        )
        self.assertEqual(missing_required_resp.status_code, 200)
        missing_html = missing_required_resp.content.decode("utf-8")
        self.assertIn("Publisher is required.", missing_html)
        self.assertIn("Publication year is required.", missing_html)
        self.assertIn("Shelf location is required.", missing_html)

    def test_member_detail_renders_role_specific_sections(self):
        student = Member.objects.create(
            owner=self.user,
            role="student",
            first_name="Arijit",
            last_name="Dey",
            date_of_birth=date(2003, 6, 15),
            email="arijit.student@example.com",
            phone="9876501111",
            guardian_phone="9876502222",
            roll_number="STU-101",
            admission_year=2023,
            status="active",
        )
        teacher = Member.objects.create(
            owner=self.user,
            role="teacher",
            first_name="Dr. Moumita",
            last_name="Kar",
            date_of_birth=date(1982, 9, 10),
            email="moumita.teacher@example.com",
            phone="9876503333",
            roll_number="EMP-409",
            specialization="Associate Professor",
            status="active",
        )
        general = Member.objects.create(
            owner=self.user,
            role="general",
            first_name="Suman",
            last_name="Paul",
            date_of_birth=date(1995, 11, 20),
            email="suman.general@example.com",
            phone="9876504444",
            roll_number="AADHAAR-1234",
            specialization="School Teacher",
            academic_notes="[Rural] Evening reader",
            status="active",
        )

        st_html = self.client.get(reverse("members:member_detail", args=[student.pk])).content.decode("utf-8")
        self.assertIn("Academic Information", st_html)
        self.assertIn("Guardian / Parent Phone", st_html)
        self.assertIn("Roll Number", st_html)
        self.assertNotIn("Faculty &amp; Employment Profile", st_html)
        self.assertNotIn("Community &amp; Membership Profile", st_html)

        tc_html = self.client.get(reverse("members:member_detail", args=[teacher.pk])).content.decode("utf-8")
        self.assertIn("Faculty &amp; Employment Profile", tc_html)
        self.assertIn("Designation / Post", tc_html)
        self.assertIn("Employee / Staff ID", tc_html)
        self.assertIn("Associate Professor", tc_html)
        self.assertNotIn("Guardian / Parent Phone", tc_html)
        self.assertNotIn("Admission Year", tc_html)
        self.assertNotIn("Academic Information", tc_html)

        gn_html = self.client.get(reverse("members:member_detail", args=[general.pk])).content.decode("utf-8")
        self.assertIn("Community &amp; Membership Profile", gn_html)
        self.assertIn("Occupation", gn_html)
        self.assertIn("Area Type", gn_html)
        self.assertIn("Rural", gn_html)
        self.assertIn("Government ID Number", gn_html)
        self.assertIn("Government ID Card", gn_html)
        self.assertNotIn("Guardian / Parent Phone", gn_html)
        self.assertNotIn("Academic Information", gn_html)
        self.assertNotIn("Faculty &amp; Employment Profile", gn_html)

        # Verify General Member Government ID card preview & endpoint via Edit Profile + Application fallback
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        buf = io.BytesIO()
        Image.new("RGB", (80, 50), color=(0, 158, 174)).save(buf, format="PNG")
        id_png = SimpleUploadedFile("voter_card.png", buf.getvalue(), content_type="image/png")

        edit_resp = self.client.post(
            reverse("members:member_edit", args=[general.pk]),
            {
                "role": "general",
                "first_name": "Suman",
                "last_name": "Paul",
                "email": "suman.general@example.com",
                "phone": "9876504444",
                "date_of_birth": "1995-11-20",
                "gender": "M",
                "status": "",
                "occupation": "School Teacher",
                "area_type": "rural",
                "roll_number": "WB/VOTER/8899",
                "govt_id_type": "voter",
                "govt_id_upload": id_png,
            },
        )
        self.assertEqual(edit_resp.status_code, 302)
        general.refresh_from_db()
        self.assertEqual(general.govt_id_type, "voter")
        self.assertTrue(bool(general.govt_id_document))

        detail_after = self.client.get(reverse("members:member_detail", args=[general.pk])).content.decode("utf-8")
        self.assertIn("Voter ID Card", detail_after)
        self.assertIn("WB/VOTER/8899", detail_after)
        self.assertIn(reverse("members:member_govt_id_document", args=[general.pk]), detail_after)

        id_doc_resp = self.client.get(reverse("members:member_govt_id_document", args=[general.pk]))
        self.assertEqual(id_doc_resp.status_code, 200)
        self.assertEqual(id_doc_resp["Content-Type"], "image/png")

        # General library Members List shows bespoke General Members table without academic filters/columns
        gm_list_html = self.client.get(reverse("members:members_list")).content.decode("utf-8")
        self.assertIn("generalMembersTable", gm_list_html)
        self.assertIn("gm-kpi-grid", gm_list_html)
        self.assertIn("Occupation &amp; Area", gm_list_html)
        self.assertIn("Govt. ID &amp; Verification", gm_list_html)
        self.assertIn("ID Card Uploaded", gm_list_html)
        self.assertNotIn("studentMembersTable", gm_list_html)
        self.assertNotIn("teacherMembersTable", gm_list_html)
        self.assertNotIn('id="semester"', gm_list_html)
        self.assertNotIn("{#", gm_list_html)
        self.assertNotIn("#}", gm_list_html)

        # Institutional library splits Students and Teachers into separate tables
        self.library.institute_type = "Institution"
        self.library.save(update_fields=["institute_type"])
        inst_list_html = self.client.get(reverse("members:members_list")).content.decode("utf-8")
        self.assertIn("studentMembersTable", inst_list_html)
        self.assertIn("teacherMembersTable", inst_list_html)
        self.assertIn("Dr. Moumita Kar", inst_list_html)
        self.assertIn("Arijit Dey", inst_list_html)

    def test_member_add_modern_layout_and_general_govt_id_upload(self):
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        get_resp = self.client.get(reverse("members:member_add"))
        self.assertEqual(get_resp.status_code, 200)
        html = get_resp.content.decode("utf-8")
        self.assertIn("mf-layout", html)
        self.assertIn("mf-studio-card", html)
        self.assertIn('id="govtIdUpload"', html)
        self.assertIn('id="mfPreviewName"', html)

        buf = io.BytesIO()
        Image.new("RGB", (60, 40), color=(0, 158, 174)).save(buf, format="PNG")
        id_file = SimpleUploadedFile("aadhaar.png", buf.getvalue(), content_type="image/png")

        post_resp = self.client.post(
            reverse("members:member_add"),
            {
                "role": "general",
                "first_name": "Dipak",
                "last_name": "Roy",
                "date_of_birth": "1992-03-14",
                "gender": "M",
                "address": "Alipurduar",
                "email": "dipak.add@example.com",
                "phone": "9876512345",
                "area_type": "urban",
                "roll_number": "1234-5678-9012",
                "govt_id_type": "aadhaar",
                "occupation": "Trader",
                "status": "active",
                "govt_id_upload": id_file,
            },
        )
        self.assertEqual(post_resp.status_code, 302)
        created = Member.objects.get(owner=self.user, email="dipak.add@example.com")
        self.assertEqual(created.role, "general")
        self.assertEqual(created.govt_id_type, "aadhaar")
        self.assertEqual(created.roll_number, "1234-5678-9012")
        self.assertTrue(bool(created.govt_id_document))

    def test_first_col_checkbox_ctrl_click_and_sticky_horizontal_scrollbar(self):
        base_dir = Path(settings.BASE_DIR)
        book_table_html = (base_dir / "templates/books/partials/book_table.html").read_text(encoding="utf-8")
        table_overflow_js = (base_dir / "static/js/table_overflow.js").read_text(encoding="utf-8")
        responsive_css = (base_dir / "static/css/responsive.css").read_text(encoding="utf-8")

        # Books table keeps selection checkbox in the first column (not Actions)
        self.assertIn('class="th-check col-center"', book_table_html)
        self.assertIn('<td class="td-check col-center">', book_table_html)
        self.assertLess(book_table_html.index('id="selectAllBooks"'), book_table_html.index('data-sort-col="1"'))
        actions_section = book_table_html[book_table_html.index('<td class="col-center col-sticky-actions">'):]
        self.assertNotIn('name="book_id"', actions_section)

        # Ctrl+Click / Cmd+Click row selection + viewport-pinned sticky scrollbar logic
        self.assertIn("e.ctrlKey || e.metaKey", table_overflow_js)
        self.assertIn("dg-sticky-check", table_overflow_js)
        self.assertIn("dg-sticky-xbar", table_overflow_js)

        # Sticky scrollbar and non-clipping overflow styles remain intact
        self.assertIn("overflow: clip !important;", responsive_css)
        self.assertIn("position: sticky;\n  bottom: 0;", responsive_css)
        self.assertIn("color: #1E293B !important;", responsive_css)

        # Live book list renders leading checkbox column
        list_html = self.client.get(reverse("books:book_list")).content.decode("utf-8")
        self.assertIn('id="selectAllBooks"', list_html)
        self.assertIn('name="book_id"', list_html)
