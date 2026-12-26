# Generated for the permanent, bibliographic copy-number sequence.

import hashlib
import json
import unicodedata

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def _normalise(value):
    return " ".join(unicodedata.normalize("NFKC", value or "").split()).casefold()


def backfill_copy_number_sequences(apps, schema_editor):
    BookCopy = apps.get_model("books", "BookCopy")
    Sequence = apps.get_model("books", "BookCopySequence")
    db = schema_editor.connection.alias
    grouped = {}

    copies = (
        BookCopy.objects.using(db)
        .select_related("book", "book__category")
        .order_by("book__owner_id", "created_at", "pk")
    )
    for copy in copies.iterator(chunk_size=1000):
        book = copy.book
        category_name = book.category.name if book.category_id else ""
        parts = [_normalise(value) for value in (category_name, book.author, book.title)]
        key = hashlib.sha256(
            json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        grouped.setdefault((book.owner_id, key), []).append(copy)

    to_update = []
    for (owner_id, key), group in grouped.items():
        for number, copy in enumerate(group, start=1):
            copy.copy_number = number
            to_update.append(copy)
        Sequence.objects.using(db).create(
            owner_id=owner_id,
            sequence_key=key,
            next_number=len(group) + 1,
        )

    if to_update:
        BookCopy.objects.using(db).bulk_update(to_update, ["copy_number"], batch_size=1000)


class Migration(migrations.Migration):

    dependencies = [
        ("books", "0004_stockaudit_stockaudititem"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="BookCopySequence",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("sequence_key", models.CharField(max_length=64)),
                ("next_number", models.PositiveIntegerField(default=1)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="book_copy_sequences", to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.AddConstraint(
            model_name="bookcopysequence",
            constraint=models.UniqueConstraint(fields=("owner", "sequence_key"), name="uniq_book_copy_sequence_per_bibliographic_key"),
        ),
        migrations.AlterField(
            model_name="bookcopy",
            name="copy_number",
            field=models.PositiveIntegerField(blank=True, help_text="Sequential physical copy number shared by books with the same subject, author, and title; edition is ignored.", null=True),
        ),
        migrations.RunPython(backfill_copy_number_sequences, migrations.RunPython.noop),
    ]
