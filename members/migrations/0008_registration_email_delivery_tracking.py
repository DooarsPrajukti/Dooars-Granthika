from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("members", "0007_alter_member_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="memberregistrationrequest",
            name="credentials_email_sent",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="memberregistrationrequest",
            name="credentials_email_sent_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="memberregistrationrequest",
            name="credentials_email_error",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="memberregistrationrequest",
            name="membership_card_email_sent",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="memberregistrationrequest",
            name="membership_card_email_sent_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="memberregistrationrequest",
            name="membership_card_email_error",
            field=models.TextField(blank=True, default=""),
        ),
    ]
