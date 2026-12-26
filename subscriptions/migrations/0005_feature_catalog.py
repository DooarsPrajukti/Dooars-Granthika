from django.db import migrations, models
import django.db.models.deletion


GROUPS = [
    ("access", "Account & Access Management", "Authentication, profiles and role-scoped access."),
    ("dashboard", "Dashboard & Overview", "Library dashboards and operational summaries."),
    ("books", "Book Management", "Catalog, book records and inventory workflows."),
    ("identification", "Book Identification", "Barcode and QR identification workflows."),
    ("circulation", "Book Circulation", "Issue, return and circulation history."),
    ("members", "Member Management", "Member records and application review."),
    ("student_portal", "Student Portal", "Student-facing catalog and account workflows."),
    ("teacher_portal", "Teacher Portal", "Teacher-facing classroom and library workflows."),
    ("member_portal", "Member Portal", "Public library member account workflows."),
    ("requests", "Book Requests & Pre-booking", "Request review and advance booking."),
    ("communications", "Communication & Notifications", "In-app, email and SMS communication controls."),
    ("reports", "Reports & Analytics", "Operational reporting and data export."),
    ("finance", "Finance & Payments", "Fines, payments and receipts."),
    ("academic", "Academic & Additional Features", "Classroom, study material and clearance workflows."),
    ("integrations", "Data, Security & Integrations", "Imports, backups, API and branding controls."),
]

# key, name, group, description, module, roles, type, status, legacy plan field, deps
FEATURES = [
    ("account_login", "Account Login", "access", "Authenticate a library administrator account.", "accounts", ["administrator"], "boolean", "implemented", "", []),
    ("account_profile", "Account Profile", "access", "View and update library account profile details.", "accounts", ["administrator"], "boolean", "implemented", "", []),
    ("library_dashboard", "Library Dashboard", "dashboard", "Open the tenant dashboard and operational overview.", "dashboards", ["administrator"], "boolean", "implemented", "", []),
    ("library_statistics", "Library Statistics", "dashboard", "View library counts and activity summaries.", "dashboards", ["administrator"], "boolean", "implemented", "", ["library_dashboard"]),
    ("book_list", "View Books", "books", "Browse and search the library book catalogue.", "books", ["administrator", "staff"], "boolean", "implemented", "", []),
    ("book_add", "Add Books", "books", "Create book records and register physical copies.", "books", ["administrator", "staff"], "boolean", "implemented", "", ["book_list"]),
    ("book_edit", "Edit Books", "books", "Update book details and copy information.", "books", ["administrator", "staff"], "boolean", "implemented", "", ["book_list"]),
    ("book_delete", "Delete Books", "books", "Remove book records when the existing workflow permits it.", "books", ["administrator"], "boolean", "implemented", "", ["book_list"]),
    ("book_categories", "Manage Book Categories", "books", "Maintain book categories and classification data.", "books", ["administrator", "staff"], "boolean", "partial", "", ["book_list"]),
    ("book_bulk_registration", "Bulk Book Registration", "books", "Register multiple physical book copies in a batch.", "books", ["administrator", "staff"], "boolean", "implemented", "", ["book_add"]),
    ("book_import", "Import Books", "books", "Import book data through supported spreadsheet workflows.", "books", ["administrator", "staff"], "boolean", "implemented", "", ["book_add"]),
    ("barcode_generation", "Barcode Generation", "identification", "Generate barcode labels for registered book copies.", "books", ["administrator", "staff"], "boolean", "implemented", "", ["book_add"]),
    ("barcode_printing", "Barcode Printing", "identification", "Print generated barcode labels.", "books", ["administrator", "staff"], "boolean", "implemented", "", ["barcode_generation"]),
    ("barcode_pdf_export", "Bulk Barcode PDF", "identification", "Generate and download barcode label PDFs in bulk.", "books", ["administrator", "staff"], "boolean", "implemented", "", ["barcode_generation"]),
    ("qr_scanning", "QR Scanning", "identification", "Scan supported QR codes in issue-desk workflows.", "portal", ["administrator", "staff"], "boolean", "implemented", "", []),
    ("book_issue", "Issue Books", "circulation", "Issue books to approved members and students.", "transactions", ["administrator", "staff"], "boolean", "implemented", "", ["book_list"]),
    ("book_return", "Return Books", "circulation", "Record returned books and close active loans.", "transactions", ["administrator", "staff"], "boolean", "implemented", "", ["book_issue"]),
    ("circulation_history", "Issue & Return History", "circulation", "Review book circulation records and transaction history.", "transactions", ["administrator", "staff"], "boolean", "implemented", "", ["book_issue"]),
    ("member_registration", "Member Registration", "members", "Create member records through the library administration workflow.", "members", ["administrator", "staff"], "boolean", "implemented", "", []),
    ("member_applications", "Member Applications", "members", "Receive and review self-registration applications.", "members", ["administrator", "staff"], "boolean", "implemented", "", ["member_registration"]),
    ("member_approval", "Member Approval", "members", "Approve or reject member applications with plan-limit validation.", "members", ["administrator"], "boolean", "implemented", "", ["member_applications"]),
    ("member_profiles", "Member Profiles", "members", "View and maintain member profile records.", "members", ["administrator", "staff"], "boolean", "implemented", "", ["member_registration"]),
    ("member_status", "Membership Status", "members", "Activate, deactivate and review membership status.", "members", ["administrator", "staff"], "boolean", "implemented", "", ["member_profiles"]),
    ("member_delete", "Delete Member Records", "members", "Delete member records through the existing administrative workflow.", "members", ["administrator"], "boolean", "implemented", "", ["member_profiles"]),
    ("student_portal", "Student Portal Access", "student_portal", "Allow eligible institutions to use the student portal.", "portal", ["student"], "boolean", "implemented", "allow_student_portal", []),
    ("student_dashboard", "Student Dashboard", "student_portal", "Open the student portal dashboard and account overview.", "portal", ["student"], "boolean", "implemented", "allow_student_portal", ["student_portal"]),
    ("student_profile", "Student Profile", "student_portal", "View student profile and account details.", "portal", ["student"], "boolean", "implemented", "allow_student_portal", ["student_portal"]),
    ("student_book_catalog", "Browse & Search Books", "student_portal", "Browse and search the student-facing book catalogue.", "portal", ["student"], "boolean", "implemented", "allow_student_portal", ["student_portal"]),
    ("student_book_details", "View Book Details & Availability", "student_portal", "View catalog details and available-copy information.", "portal", ["student"], "boolean", "implemented", "allow_student_portal", ["student_book_catalog"]),
    ("student_borrowed_books", "Borrowed Books & Due Dates", "student_portal", "Review active loans and due dates.", "portal", ["student"], "boolean", "implemented", "allow_student_portal", ["student_portal"]),
    ("student_book_requests", "Book Requests", "student_portal", "Submit and track student book requests.", "portal", ["student"], "boolean", "implemented", "allow_student_portal", ["student_portal"]),
    ("student_prebooking", "Book Pre-booking", "student_portal", "Place a pre-booking when the institution plan allows advance booking.", "portal", ["student"], "boolean", "implemented", "allow_advance_booking", ["student_portal", "student_book_requests", "advance_booking"]),
    ("student_renewals", "Renewal Requests", "student_portal", "Submit and track loan renewal requests.", "portal", ["student"], "boolean", "implemented", "allow_student_portal", ["student_portal", "student_borrowed_books"]),
    ("student_fines", "Fine Information", "student_portal", "View fine information associated with student loans.", "portal", ["student"], "boolean", "partial", "allow_student_portal", ["student_portal"]),
    ("student_payment_history", "Payment History", "student_portal", "View available student payment history records.", "portal", ["student"], "boolean", "partial", "allow_student_portal", ["student_portal"]),
    ("student_notifications", "Student Notifications", "student_portal", "View student portal notification messages.", "portal", ["student"], "boolean", "implemented", "allow_student_portal", ["student_portal"]),
    ("teacher_portal", "Teacher Portal Access", "teacher_portal", "Allow eligible institutions to use the teacher portal.", "portal", ["teacher"], "boolean", "implemented", "allow_teacher_portal", []),
    ("teacher_dashboard", "Teacher Dashboard", "teacher_portal", "Open the teacher portal dashboard.", "portal", ["teacher"], "boolean", "implemented", "allow_teacher_portal", ["teacher_portal"]),
    ("teacher_profile", "Teacher Profile", "teacher_portal", "View teacher profile and account details.", "portal", ["teacher"], "boolean", "implemented", "allow_teacher_portal", ["teacher_portal"]),
    ("teacher_book_catalog", "Teacher Book Catalog", "teacher_portal", "Browse the catalogue available to teachers.", "portal", ["teacher"], "boolean", "implemented", "allow_teacher_portal", ["teacher_portal"]),
    ("teacher_borrowing", "Teacher Borrowing Information", "teacher_portal", "Review teacher loans and borrowing information.", "portal", ["teacher"], "boolean", "implemented", "allow_teacher_portal", ["teacher_portal"]),
    ("teacher_classrooms", "Classrooms", "academic", "Create and manage teacher classrooms.", "portal", ["teacher"], "boolean", "implemented", "allow_teacher_portal", ["teacher_portal"]),
    ("teacher_study_materials", "Study Materials", "academic", "Upload and manage classroom study materials.", "portal", ["teacher"], "boolean", "implemented", "allow_teacher_portal", ["teacher_classrooms"]),
    ("member_portal", "Member Portal Access", "member_portal", "Allow eligible public libraries to use the member portal.", "portal", ["member"], "boolean", "implemented", "allow_member_portal", []),
    ("member_dashboard", "Member Dashboard", "member_portal", "Open the member portal dashboard.", "portal", ["member"], "boolean", "implemented", "allow_member_portal", ["member_portal"]),
    ("member_profile", "Member Profile", "member_portal", "View member profile and account details.", "portal", ["member"], "boolean", "implemented", "allow_member_portal", ["member_portal"]),
    ("member_book_catalog", "Member Book Catalog & Search", "member_portal", "Browse and search the member-facing book catalogue.", "portal", ["member"], "boolean", "implemented", "allow_member_portal", ["member_portal"]),
    ("member_borrowing_history", "Borrowing History", "member_portal", "Review active and previous member loans.", "portal", ["member"], "boolean", "implemented", "allow_member_portal", ["member_portal"]),
    ("member_book_requests", "Member Book Requests", "requests", "Submit and track book requests from a member account.", "portal", ["member"], "boolean", "implemented", "allow_member_portal", ["member_portal"]),
    ("member_prebooking", "Member Pre-booking", "requests", "Place a member book pre-booking when enabled by the plan.", "portal", ["member"], "boolean", "implemented", "allow_advance_booking", ["member_portal", "member_book_requests", "advance_booking"]),
    ("member_renewals", "Member Renewal Requests", "member_portal", "Submit loan renewal requests from a member account.", "portal", ["member"], "boolean", "implemented", "allow_member_portal", ["member_portal", "member_borrowing_history"]),
    ("member_fines", "Member Fine Information", "member_portal", "View member fine information.", "portal", ["member"], "boolean", "partial", "allow_member_portal", ["member_portal"]),
    ("member_payment_history", "Member Payment History", "member_portal", "View available member payment history records.", "portal", ["member"], "boolean", "partial", "allow_member_portal", ["member_portal"]),
    ("member_notifications", "Member Notifications", "member_portal", "View notifications in the member portal.", "portal", ["member"], "boolean", "implemented", "allow_member_portal", ["member_portal"]),
    ("request_review", "Request Approval & Rejection", "requests", "Review and resolve member and student book requests.", "portal", ["administrator", "staff"], "boolean", "implemented", "", []),
    ("loan_renewal", "Loan Renewal", "circulation", "Renew an active book loan through the library workflow.", "transactions", ["administrator", "staff"], "boolean", "implemented", "", []),
    ("overdue_management", "Overdue Management", "circulation", "Review overdue loans and manage associated fine workflows.", "transactions", ["administrator", "staff"], "boolean", "implemented", "", []),
    ("advance_booking", "Advance Booking", "requests", "Enable book pre-booking through supported portals.", "portal", ["student", "member"], "boolean", "implemented", "allow_advance_booking", []),
    ("booking_status", "Booking Status & History", "requests", "Track pre-booking status and history.", "portal", ["student", "member"], "boolean", "implemented", "allow_advance_booking", ["advance_booking"]),
    ("in_app_notifications", "In-app Notifications", "communications", "Deliver application and library notifications inside the product.", "dashboards", ["administrator", "staff", "student", "teacher", "member"], "boolean", "implemented", "", []),
    ("email_reminders", "Email Reminders", "communications", "Send supported reminder emails through the configured email service.", "transactions", ["administrator", "member"], "boolean", "implemented", "allow_email_reminders", []),
    ("sms_notifications", "SMS Notifications", "communications", "Use the configured SMS notification integration.", "transactions", ["administrator", "member"], "boolean", "partial", "allow_sms", []),
    ("overdue_reminders", "Overdue Reminders", "communications", "Send supported overdue reminders.", "transactions", ["administrator", "member"], "boolean", "implemented", "allow_email_reminders", ["email_reminders"]),
    ("reports", "Reports & Analytics", "reports", "Open supported library reports and analytics.", "reports", ["administrator", "staff"], "boolean", "implemented", "allow_reports", []),
    ("data_export", "Data Export", "reports", "Export supported book and operational records.", "books", ["administrator", "staff"], "boolean", "implemented", "allow_export", []),
    ("fine_management", "Fine Management", "finance", "Manage fines and overdue charges.", "transactions", ["administrator", "staff"], "boolean", "implemented", "", []),
    ("payment_management", "Payment Management", "finance", "Record supported member payments.", "finance", ["administrator", "staff"], "boolean", "implemented", "", []),
    ("payment_receipts", "Payment Receipts", "finance", "Generate and view payment receipts.", "finance", ["administrator", "staff"], "boolean", "implemented", "", ["payment_management"]),
    ("clearance_certificates", "Library Clearance", "academic", "Review and issue supported library clearance certificates.", "portal", ["administrator", "student", "teacher", "member"], "boolean", "implemented", "", []),
    ("backup_download", "Data Backup Download", "integrations", "Download an available library data backup.", "core", ["administrator"], "boolean", "implemented", "", []),
    ("api_access", "REST API Access", "integrations", "Allow API endpoints that explicitly require plan API access.", "api", ["administrator", "integration"], "boolean", "partial", "allow_api_access", []),
    ("custom_branding", "Custom Branding", "integrations", "Configure supported library logo and branding options.", "accounts", ["administrator"], "boolean", "implemented", "allow_custom_branding", []),
    ("priority_support", "Priority Support", "communications", "Flag the institution for priority support handling.", "support", ["administrator"], "boolean", "implemented", "priority_support", []),
    ("member_limit", "Maximum Members", "members", "Maximum active member records allowed by the plan.", "members", ["administrator"], "limit", "implemented", "max_members", []),
    ("book_limit", "Maximum Book Titles", "books", "Maximum bibliographic book records allowed by the plan.", "books", ["administrator"], "limit", "implemented", "max_books", []),
    ("book_copy_limit", "Maximum Book Copies", "books", "Maximum physical book copies allowed by the plan.", "books", ["administrator"], "limit", "implemented", "max_book_copies", []),
    ("staff_limit", "Maximum Staff Accounts", "access", "Maximum staff accounts allowed by the plan. The project has a configured field but does not currently apply it to tenant staff creation.", "accounts", ["administrator"], "limit", "partial", "max_staff", []),
]


def seed_catalog(apps, schema_editor):
    Group = apps.get_model("subscriptions", "FeatureGroup")
    Feature = apps.get_model("subscriptions", "Feature")
    Entitlement = apps.get_model("subscriptions", "PlanEntitlement")
    Plan = apps.get_model("subscriptions", "Plan")
    group_ids = {}
    for order, (key, name, description) in enumerate(GROUPS):
        group, _ = Group.objects.using(schema_editor.connection.alias).get_or_create(
            key=key, defaults={"name": name, "description": description, "sort_order": order * 10}
        )
        group_ids[key] = group
    feature_ids = {}
    for order, row in enumerate(FEATURES):
        key, name, group, description, module, roles, kind, status, legacy, deps = row
        feature, _ = Feature.objects.using(schema_editor.connection.alias).get_or_create(
            key=key,
            defaults={
                "name": name, "group": group_ids[group], "description": description,
                "module": module, "applicable_roles": roles, "feature_type": kind,
                "implementation_status": status, "legacy_plan_field": legacy,
                "default_enabled": False, "is_active": True, "sort_order": order * 10,
            },
        )
        feature_ids[key] = feature
    for row in FEATURES:
        key, name, group, description, module, roles, kind, status, legacy, deps = row
        if deps:
            feature_ids[key].dependencies.set([feature_ids[dep] for dep in deps])
    for plan in Plan.objects.using(schema_editor.connection.alias).all().iterator():
        for row in FEATURES:
            key, name, group, description, module, roles, kind, status, legacy, deps = row
            if not legacy:
                continue
            field_value = getattr(plan, legacy, None)
            enabled = True if kind == "limit" or not legacy else bool(field_value)
            if key == "student_prebooking":
                enabled = bool(plan.allow_advance_booking and plan.allow_student_portal)
            elif key == "member_prebooking":
                enabled = bool(plan.allow_advance_booking and plan.allow_member_portal)
            Entitlement.objects.using(schema_editor.connection.alias).update_or_create(
                plan_id=plan.pk,
                feature_id=feature_ids[key].pk,
                defaults={"is_enabled": enabled, "value": {"limit": field_value} if kind == "limit" else {}},
            )


def unseed_catalog(apps, schema_editor):
    Entitlement = apps.get_model("subscriptions", "PlanEntitlement")
    Feature = apps.get_model("subscriptions", "Feature")
    Group = apps.get_model("subscriptions", "FeatureGroup")
    Plan = apps.get_model("subscriptions", "Plan")
    Plan.objects.using(schema_editor.connection.alias).update(feature_catalog_managed=False)
    Entitlement.objects.using(schema_editor.connection.alias).all().delete()
    Feature.objects.using(schema_editor.connection.alias).all().delete()
    Group.objects.using(schema_editor.connection.alias).all().delete()


class Migration(migrations.Migration):
    dependencies = [("subscriptions", "0004_plan_limits_optional")]

    operations = [
        migrations.AddField(
            model_name="plan",
            name="feature_catalog_managed",
            field=models.BooleanField(default=False),
        ),
        migrations.CreateModel(
            name="FeatureGroup",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("key", models.SlugField(max_length=80, unique=True)),
                ("name", models.CharField(max_length=120)),
                ("description", models.TextField(blank=True)),
                ("sort_order", models.PositiveSmallIntegerField(default=0)),
                ("is_active", models.BooleanField(default=True)),
            ],
            options={"ordering": ["sort_order", "name"]},
        ),
        migrations.CreateModel(
            name="Feature",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("key", models.SlugField(max_length=100, unique=True)),
                ("name", models.CharField(max_length=140)),
                ("description", models.TextField()),
                ("module", models.CharField(max_length=80)),
                ("applicable_roles", models.JSONField(blank=True, default=list)),
                ("feature_type", models.CharField(choices=[("boolean", "Boolean"), ("limit", "Limit"), ("configurable", "Configurable")], default="boolean", max_length=20)),
                ("implementation_status", models.CharField(choices=[("implemented", "Implemented"), ("partial", "Partially implemented"), ("planned", "Planned"), ("unimplemented", "Unimplemented"), ("deprecated", "Deprecated")], default="implemented", max_length=20)),
                ("configuration_options", models.JSONField(blank=True, default=dict)),
                ("default_enabled", models.BooleanField(default=False)),
                ("is_active", models.BooleanField(default=True)),
                ("legacy_plan_field", models.CharField(blank=True, max_length=80)),
                ("sort_order", models.PositiveSmallIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("dependencies", models.ManyToManyField(blank=True, related_name="required_by", to="subscriptions.feature")),
                ("group", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="features", to="subscriptions.featuregroup")),
            ],
            options={"ordering": ["group__sort_order", "sort_order", "name"]},
        ),
        migrations.CreateModel(
            name="PlanEntitlement",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("is_enabled", models.BooleanField(default=False)),
                ("value", models.JSONField(blank=True, default=dict)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("feature", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="plan_entitlements", to="subscriptions.feature")),
                ("plan", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="feature_entitlements", to="subscriptions.plan")),
            ],
            options={"ordering": ["feature__group__sort_order", "feature__sort_order"]},
        ),
        migrations.AddConstraint(
            model_name="planentitlement",
            constraint=models.UniqueConstraint(fields=("plan", "feature"), name="unique_plan_feature_entitlement"),
        ),
        migrations.RunPython(seed_catalog, unseed_catalog),
    ]
