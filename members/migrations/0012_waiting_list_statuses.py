from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("members", "0011_memberapplicationresponse_and_document_log_kind"),
    ]

    operations = [
        migrations.AlterField(
            model_name="memberregistrationrequest",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending_payment", "Pending Payment"),
                    ("pending_approval", "Pending Admin Approval"),
                    ("waiting_list", "Waiting List"),
                    ("approved", "Approved"),
                    ("rejected", "Rejected"),
                ],
                db_index=True,
                default="pending_payment",
                max_length=25,
            ),
        ),
        migrations.AlterField(
            model_name="memberapplication",
            name="status",
            field=models.CharField(
                choices=[
                    ("submitted", "Submitted"),
                    ("id_verification", "ID Verification"),
                    ("document_verification", "Document Verification"),
                    ("under_review", "Under Review"),
                    ("waiting_list", "Waiting List"),
                    ("information_required", "Information Required"),
                    ("response_received", "Information Received"),
                    ("approved", "Approved"),
                    ("rejected", "Rejected"),
                    ("account_activated", "Account Activated"),
                ],
                db_index=True,
                default="submitted",
                max_length=24,
            ),
        ),
        migrations.AlterField(
            model_name="memberapplicationstatushistory",
            name="new_status",
            field=models.CharField(
                choices=[
                    ("submitted", "Submitted"),
                    ("id_verification", "ID Verification"),
                    ("document_verification", "Document Verification"),
                    ("under_review", "Under Review"),
                    ("waiting_list", "Waiting List"),
                    ("information_required", "Information Required"),
                    ("response_received", "Information Received"),
                    ("approved", "Approved"),
                    ("rejected", "Rejected"),
                    ("account_activated", "Account Activated"),
                ],
                max_length=24,
            ),
        ),
        migrations.AlterField(
            model_name="memberapplicationstatushistory",
            name="previous_status",
            field=models.CharField(
                blank=True,
                choices=[
                    ("submitted", "Submitted"),
                    ("id_verification", "ID Verification"),
                    ("document_verification", "Document Verification"),
                    ("under_review", "Under Review"),
                    ("waiting_list", "Waiting List"),
                    ("information_required", "Information Required"),
                    ("response_received", "Information Received"),
                    ("approved", "Approved"),
                    ("rejected", "Rejected"),
                    ("account_activated", "Account Activated"),
                ],
                max_length=24,
            ),
        ),
    ]
