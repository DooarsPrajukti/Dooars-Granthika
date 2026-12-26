from django.db import migrations, models
from django.db.models import Q
import django.core.validators
import django.db.models.deletion


def remove_staff_quota_from_catalog(apps, schema_editor):
    Feature = apps.get_model("subscriptions", "Feature")
    Feature.objects.using(schema_editor.connection.alias).filter(key="staff_limit").update(
        is_active=False, implementation_status="deprecated"
    )


class Migration(migrations.Migration):
    dependencies = [("subscriptions", "0005_feature_catalog")]

    operations = [
        migrations.AlterField(
            model_name="plan", name="name",
            field=models.CharField(blank=True, default="", max_length=80),
        ),
        migrations.AlterField(
            model_name="plan", name="slug",
            field=models.SlugField(blank=True, default=None, max_length=80, null=True),
        ),
        migrations.AlterField(
            model_name="plan", name="price",
            field=models.DecimalField(blank=True, decimal_places=2, default=None, max_digits=10, null=True, validators=[django.core.validators.MinValueValidator(0)]),
        ),
        migrations.AlterField(
            model_name="plan", name="billing_cycle",
            field=models.CharField(blank=True, choices=[("monthly", "Monthly"), ("yearly", "Yearly")], default="", max_length=10),
        ),
        migrations.AlterField(
            model_name="plan", name="duration_days",
            field=models.PositiveIntegerField(blank=True, default=None, help_text="Subscription validity in days (30 = monthly, 365 = yearly).", null=True),
        ),
        migrations.AddField(
            model_name="plan", name="is_draft",
            field=models.BooleanField(db_index=True, default=False),
        ),
        migrations.AddConstraint(
            model_name="plan",
            constraint=models.UniqueConstraint(condition=~Q(name=""), fields=("name",), name="unique_nonblank_plan_name"),
        ),
        migrations.AddConstraint(
            model_name="plan",
            constraint=models.UniqueConstraint(condition=Q(slug__isnull=False) & ~Q(slug=""), fields=("slug",), name="unique_nonblank_plan_slug"),
        ),
        migrations.CreateModel(
            name="CommonFeature",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("is_enabled", models.BooleanField(default=False)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("feature", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="common_configuration", to="subscriptions.feature")),
            ],
            options={"ordering": ["feature__group__sort_order", "feature__sort_order"]},
        ),
        migrations.RunPython(remove_staff_quota_from_catalog, migrations.RunPython.noop),
    ]
