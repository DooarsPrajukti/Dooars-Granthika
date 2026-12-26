from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("subscriptions", "0008_blank_plan_defaults")]

    operations = [
        migrations.AlterField(
            model_name="plan",
            name="max_staff",
            field=models.PositiveIntegerField(
                blank=True,
                default=None,
                help_text="Legacy field retained for existing records; staff limits are not supported.",
                null=True,
            ),
        ),
    ]
