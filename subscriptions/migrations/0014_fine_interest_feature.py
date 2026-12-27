from django.db import migrations


def seed_fine_interest_feature(apps, schema_editor):
    Group = apps.get_model("subscriptions", "FeatureGroup")
    Feature = apps.get_model("subscriptions", "Feature")
    alias = schema_editor.connection.alias

    group = Group.objects.using(alias).filter(key="finance").first()
    if group is None:
        group, _ = Group.objects.using(alias).get_or_create(
            key="finance",
            defaults={
                "name": "Finance & Payments",
                "description": "Fines, payments and receipts.",
                "sort_order": 120,
            },
        )

    feat, _ = Feature.objects.using(alias).get_or_create(
        key="fine_interest",
        defaults={
            "name": "Overdue Fine Interest & Due Dates",
            "group": group,
            "description": "Configure payment due periods and automatic overdue interest rates on unpaid fines.",
            "module": "finance",
            "applicable_roles": ["administrator", "staff", "student", "member"],
            "feature_type": "boolean",
            "implementation_status": "implemented",
            "default_enabled": False,
            "is_active": True,
            "is_globally_locked": False,
            "sort_order": 55,
        },
    )
    fine_mgmt = Feature.objects.using(alias).filter(key="fine_management").first()
    if fine_mgmt is not None:
        feat.dependencies.add(fine_mgmt)


class Migration(migrations.Migration):

    dependencies = [
        ("subscriptions", "0013_centralized_feature_control"),
    ]

    operations = [
        migrations.RunPython(seed_fine_interest_feature, migrations.RunPython.noop),
    ]
