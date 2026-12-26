from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("members", "0010_memberapplication_memberapplicationdocumentaccesslog_and_more"),
    ]

    operations = [
        migrations.CreateModel(
            name="MemberApplicationResponse",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("message", models.TextField(blank=True)),
                ("attachment", models.BinaryField(blank=True, null=True)),
                ("attachment_name", models.CharField(blank=True, max_length=180)),
                ("attachment_mime_type", models.CharField(blank=True, max_length=50)),
                ("submitted_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("application", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="responses", to="members.memberapplication")),
            ],
            options={"ordering": ["submitted_at", "pk"]},
        ),
        migrations.AlterField(
            model_name="memberapplicationdocumentaccesslog",
            name="document_kind",
            field=models.CharField(choices=[("identity", "Identity Document"), ("photo", "Profile Photo"), ("response", "Applicant Response Attachment")], max_length=20),
        ),
    ]
