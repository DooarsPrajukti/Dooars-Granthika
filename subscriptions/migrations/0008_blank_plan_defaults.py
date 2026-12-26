from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("subscriptions", "0007_custom_plan_tier")]

    operations = [
        migrations.AlterField(
            model_name="plan",
            name="max_members",
            field=models.PositiveIntegerField(blank=True, default=None, help_text="Max member registrations allowed. Leave blank for unlimited.", null=True),
        ),
        migrations.AlterField(
            model_name="plan",
            name="max_books",
            field=models.PositiveIntegerField(blank=True, default=None, help_text="Max bibliographic Book records allowed. Leave blank for unlimited.", null=True),
        ),
        migrations.AlterField(
            model_name="plan",
            name="max_book_copies",
            field=models.PositiveIntegerField(blank=True, default=None, help_text="Max total BookCopy records allowed. Leave blank for unlimited.", null=True),
        ),
        migrations.AlterField(
            model_name="plan",
            name="is_active",
            field=models.BooleanField(default=False, help_text="Inactive plans are hidden from the Plans page."),
        ),
        migrations.AlterField(
            model_name="plan",
            name="is_draft",
            field=models.BooleanField(db_index=True, default=True),
        ),
    ]
