from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("dashboards", "0003_alter_librarynotification_notif_type"),
    ]

    operations = [
        migrations.AlterField(
            model_name="librarynotification",
            name="notif_type",
            field=models.CharField(
                choices=[
                    ("prebooking", "New Book Pre-Booking"),
                    ("prebooking_ready", "Pre-Booked Book Ready"),
                    ("prebooking_cancelled", "Pre-Booking Cancelled"),
                    ("clearance_request", "Library Clearance Request"),
                    ("application", "Registration Application"),
                    ("general", "General"),
                ],
                default="general",
                max_length=30,
            ),
        ),
    ]
