from django.db import migrations, models
import django.db.models.deletion


NEW_FEATURES = [
    ("stock_audit", "Stock Audit", "books", "Review, scan, reconcile, and export physical book stock audits.", "books", ["administrator", "staff"], ["book_list"]),
    ("book_cover_management", "Book Cover Management", "books", "Upload and serve book cover images.", "books", ["administrator", "staff"], ["book_edit"]),
    ("finance_operations", "Finance Operations", "finance", "Manage income, expenses, cash book, vendors, purchases, and finance audit records.", "finance", ["administrator", "staff"], ["payment_management"]),
    ("finance_reports", "Finance Reports", "finance", "View daily collection and profit and loss reports.", "finance", ["administrator", "staff"], ["reports"]),
    ("online_payments", "Online Payments", "finance", "Create and verify supported online membership and fine payments.", "finance", ["administrator", "member"], ["payment_management"]),
    ("income_management", "Income Management", "finance", "Review library income records.", "finance", ["administrator", "staff"], ["payment_management"]),
    ("expense_management", "Expense Management", "finance", "Create, edit, and remove library expense records.", "finance", ["administrator", "staff"], ["payment_management"]),
    ("procurement_management", "Vendor & Purchase Management", "finance", "Manage vendors, purchase orders, and payment status.", "finance", ["administrator", "staff"], ["payment_management"]),
    ("finance_audit_log", "Finance Audit Log", "finance", "View finance audit history.", "finance", ["administrator"], ["payment_management"]),
    ("academic_records", "Academic Records", "academic", "Manage departments, courses, academic years, and semesters.", "members", ["administrator", "staff"], ["member_profiles"]),
    ("member_edit", "Edit Member Records", "members", "Update existing member details and perform supported batch member changes.", "members", ["administrator", "staff"], ["member_profiles"]),
]


def seed_features(apps, schema_editor):
    Feature = apps.get_model("subscriptions", "Feature")
    PlanEntitlement = apps.get_model("subscriptions", "PlanEntitlement")
    Plan = apps.get_model("subscriptions", "Plan")
    alias = schema_editor.connection.alias
    for key, name, group_key, description, module, roles, dependencies in NEW_FEATURES:
        group = apps.get_model("subscriptions", "FeatureGroup").objects.using(alias).get(key=group_key)
        feature, _ = Feature.objects.using(alias).get_or_create(
            key=key,
            defaults={
                "name": name,
                "group_id": group.pk,
                "description": description,
                "module": module,
                "applicable_roles": roles,
                "feature_type": "boolean",
                "implementation_status": "implemented",
                "default_enabled": True,
                "is_active": True,
                "sort_order": 900,
            },
        )
        feature.dependencies.set(
            Feature.objects.using(alias).filter(key__in=dependencies).values_list("pk", flat=True)
        )

        # Managed plans inherit the closest existing entitlement for the new
        # sub-module so this registry expansion does not unexpectedly remove
        # access that the broader feature already granted.
        for plan in Plan.objects.using(alias).filter(feature_catalog_managed=True).iterator():
            parent = PlanEntitlement.objects.using(alias).filter(plan=plan, feature__key=dependencies[0]).first()
            if parent:
                PlanEntitlement.objects.using(alias).get_or_create(
                    plan=plan,
                    feature=feature,
                    defaults={"is_enabled": parent.is_enabled, "value": parent.value},
                )


class Migration(migrations.Migration):
    dependencies = [("subscriptions", "0009_retire_staff_plan_default")]

    operations = [
        migrations.CreateModel(
            name="LibraryFeatureSetting",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("is_enabled", models.BooleanField(default=True)),
                ("effective_enabled", models.BooleanField(default=False)),
                ("plan_eligible", models.BooleanField(default=False)),
                ("is_locked", models.BooleanField(default=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("feature", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="library_settings", to="subscriptions.feature")),
                ("library", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="feature_settings", to="accounts.library")),
            ],
            options={"ordering": ["feature__group__sort_order", "feature__sort_order", "feature__name"]},
        ),
        migrations.AddConstraint(
            model_name="libraryfeaturesetting",
            constraint=models.UniqueConstraint(fields=("library", "feature"), name="unique_library_feature_setting"),
        ),
        migrations.RunPython(seed_features, migrations.RunPython.noop),
    ]
