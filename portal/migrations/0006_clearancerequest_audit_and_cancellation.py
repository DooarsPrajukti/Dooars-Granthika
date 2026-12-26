import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("portal", "0005_bookacquisitionrequest_clearancerequest_bookreview"),
    ]

    operations = [
        migrations.AddField(
            model_name="clearancerequest",
            name="cancelled_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="clearancerequest",
            name="cancellation_reason",
            field=models.TextField(blank=True),
        ),
        migrations.AlterField(
            model_name="clearancerequest",
            name="reason",
            field=models.CharField(
                choices=[
                    ("graduation", "Course Completion / Graduation"),
                    ("retirement", "Retirement"),
                    ("transfer", "Transfer"),
                    ("resignation", "Resignation"),
                    ("membership_end", "End of Membership"),
                    ("other", "Other"),
                ],
                default="other",
                max_length=24,
            ),
        ),
        migrations.AlterField(
            model_name="clearancerequest",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending", "Pending Review"),
                    ("approved", "Approved / Cleared"),
                    ("rejected", "Rejected"),
                    ("cancelled", "Cancelled"),
                ],
                db_index=True,
                default="pending",
                max_length=20,
            ),
        ),
        migrations.CreateModel(
            name="ClearanceRequestAudit",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("from_status", models.CharField(blank=True, max_length=20)),
                ("to_status", models.CharField(max_length=20)),
                ("reason", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("actor", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="clearance_request_audits", to=settings.AUTH_USER_MODEL)),
                ("clearance_request", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="audit_entries", to="portal.clearancerequest")),
            ],
            options={"ordering": ["created_at", "pk"]},
        ),
    ]
