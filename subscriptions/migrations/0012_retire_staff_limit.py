from django.db import migrations


def retire_staff_limit(apps, schema_editor):
    Feature = apps.get_model("subscriptions", "Feature")
    Feature.objects.using(schema_editor.connection.alias).filter(key="staff_limit").update(
        implementation_status="deprecated",
        description=(
            "Libraries use one administrator account. Additional library staff accounts "
            "are not supported, so this plan quota is retired."
        ),
    )


class Migration(migrations.Migration):
    dependencies = [("subscriptions", "0011_feature_implementation_status")]

    operations = [migrations.RunPython(retire_staff_limit, migrations.RunPython.noop)]
