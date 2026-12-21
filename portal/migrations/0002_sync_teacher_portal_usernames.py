from django.db import migrations


def sync_teacher_usernames(apps, schema_editor):
    Member = apps.get_model("members", "Member")
    User = apps.get_model("auth", "User")

    teachers = Member.objects.select_related("user").filter(
        role="teacher",
        user__isnull=False,
    )
    for teacher in teachers:
        member_id = (teacher.member_id or "").strip()
        if not member_id or len(member_id) > 150:
            continue
        user = teacher.user
        if user.username == member_id:
            continue
        if User.objects.filter(username__iexact=member_id).exclude(pk=user.pk).exists():
            continue
        user.username = member_id
        user.save(update_fields=["username"])


def noop_reverse(apps, schema_editor):
    # Original auto-generated USR... usernames cannot be reconstructed safely.
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("portal", "0001_initial"),
        ("members", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(sync_teacher_usernames, noop_reverse),
    ]
