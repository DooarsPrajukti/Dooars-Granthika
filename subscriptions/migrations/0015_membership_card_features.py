from django.db import migrations


CARD_FORMAT_FEATURES = [
    (
        "card_paper",
        "Paper Membership Card (A5 Foldable)",
        "Issue and download the printable A5 Landscape Foldable Paper Membership Card.",
        True,
        45,
    ),
    (
        "card_pvc",
        "PVC Membership Card (CR80 Double-Sided)",
        "Issue and download the double-sided CR80 PVC Membership Card (Front & Back).",
        False,
        46,
    ),
    (
        "card_digital",
        "Digital Membership Card (Single-Sided)",
        "Provide the single-sided Digital Membership Card for mobile and quick QR verification.",
        True,
        47,
    ),
]


def seed_membership_card_features(apps, schema_editor):
    Group = apps.get_model("subscriptions", "FeatureGroup")
    Feature = apps.get_model("subscriptions", "Feature")
    Plan = apps.get_model("subscriptions", "Plan")
    PlanEntitlement = apps.get_model("subscriptions", "PlanEntitlement")
    alias = schema_editor.connection.alias

    group = Group.objects.using(alias).filter(key="identification").first()
    if group is None:
        group, _ = Group.objects.using(alias).get_or_create(
            key="identification",
            defaults={
                "name": "Identification & Cards",
                "description": "Barcodes, QR verification, and library membership cards.",
                "sort_order": 50,
            },
        )

    created_features = {}
    for key, name, description, default_enabled, sort_order in CARD_FORMAT_FEATURES:
        feat, _ = Feature.objects.using(alias).get_or_create(
            key=key,
            defaults={
                "name": name,
                "group": group,
                "description": description,
                "module": "members",
                "applicable_roles": ["administrator", "staff", "student", "teacher", "member"],
                "feature_type": "boolean",
                "implementation_status": "implemented",
                "default_enabled": default_enabled,
                "is_active": True,
                "is_globally_locked": False,
                "sort_order": sort_order,
            },
        )
        created_features[key] = feat

    # Preserve existing A5 paper card access for managed plans that already allow barcode_generation.
    barcode_feat = Feature.objects.using(alias).filter(key="barcode_generation").first()
    paper_feat = created_features["card_paper"]
    if barcode_feat is not None:
        for plan in Plan.objects.using(alias).filter(feature_catalog_managed=True):
            has_barcode = PlanEntitlement.objects.using(alias).filter(
                plan=plan, feature=barcode_feat, is_enabled=True
            ).exists()
            if has_barcode:
                PlanEntitlement.objects.using(alias).get_or_create(
                    plan=plan,
                    feature=paper_feat,
                    defaults={"is_enabled": True},
                )


class Migration(migrations.Migration):

    dependencies = [
        ("subscriptions", "0014_fine_interest_feature"),
    ]

    operations = [
        migrations.RunPython(seed_membership_card_features, migrations.RunPython.noop),
    ]
