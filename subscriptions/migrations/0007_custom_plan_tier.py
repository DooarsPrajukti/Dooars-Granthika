from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("subscriptions", "0006_blank_custom_plans")]

    operations = [
        migrations.AlterField(
            model_name="plan",
            name="tier",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "Custom / Unranked"),
                    ("free", "Free"),
                    ("basic", "Basic"),
                    ("silver", "Silver"),
                    ("gold", "Gold"),
                    ("pro", "Pro"),
                    ("enterprise", "Enterprise"),
                ],
                db_index=True,
                default="",
                max_length=20,
            ),
        ),
    ]
