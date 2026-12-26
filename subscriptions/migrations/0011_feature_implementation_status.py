from django.db import migrations


IMPLEMENTED_FEATURE_KEYS = (
    "book_categories",
    "api_access",
    "student_fines",
    "student_payment_history",
    "member_fines",
    "member_payment_history",
)


def update_feature_statuses(apps, schema_editor):
    Feature = apps.get_model("subscriptions", "Feature")
    alias = schema_editor.connection.alias
    Feature.objects.using(alias).filter(key__in=IMPLEMENTED_FEATURE_KEYS).update(
        implementation_status="implemented"
    )
    # Keep SMS unavailable in plans until the owner configures a delivery provider.
    Feature.objects.using(alias).filter(key="sms_notifications").update(
        implementation_status="planned", default_enabled=False
    )


class Migration(migrations.Migration):
    dependencies = [("subscriptions", "0010_library_feature_settings")]

    operations = [migrations.RunPython(update_feature_statuses, migrations.RunPython.noop)]
