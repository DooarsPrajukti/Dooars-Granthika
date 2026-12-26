from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("subscriptions", "0003_plan_allow_member_portal_plan_allow_student_portal_and_more"),
    ]

    operations = [
        migrations.AlterField(
            model_name="plan",
            name="max_members",
            field=models.PositiveIntegerField(blank=True, default=50, help_text="Max member registrations allowed. Leave blank for unlimited.", null=True),
        ),
        migrations.AlterField(
            model_name="plan",
            name="max_books",
            field=models.PositiveIntegerField(blank=True, default=500, help_text="Max bibliographic Book records allowed. Leave blank for unlimited.", null=True),
        ),
        migrations.AlterField(
            model_name="plan",
            name="max_staff",
            field=models.PositiveIntegerField(blank=True, default=2, help_text="Max staff (non-superuser) accounts allowed. Leave blank for unlimited.", null=True),
        ),
        migrations.AlterField(
            model_name="plan",
            name="max_book_copies",
            field=models.PositiveIntegerField(blank=True, default=1000, help_text="Max total BookCopy records allowed. Leave blank for unlimited.", null=True),
        ),
    ]
