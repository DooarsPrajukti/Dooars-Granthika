from django.db import migrations


def sync_all_member_usernames(apps, schema_editor):
    """
    Ensure existing library members (teacher, student, general) use their
    member_id as their linked portal User.username.
    Superuser and Company Staff IDs are intentionally untouched.
    """
    Member = apps.get_model("members", "Member")
    User = apps.get_model("auth", "User")

    members = Member.objects.select_related("user").filter(user__isnull=False)
    for member in members:
        member_id = (member.member_id or "").strip()
        if not member_id or len(member_id) > 150:
            continue
        user = member.user
        if user.is_superuser or user.is_staff:
            continue
        if user.username == member_id:
            continue
        if User.objects.filter(username__iexact=member_id).exclude(pk=user.pk).exists():
            continue
        user.username = member_id
        user.save(update_fields=["username"])


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("portal", "0002_sync_teacher_portal_usernames"),
        ("members", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(sync_all_member_usernames, noop_reverse),
    ]
