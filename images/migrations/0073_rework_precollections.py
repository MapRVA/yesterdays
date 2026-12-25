"""Rework PreCollection/PreImage into an ordered, staged review queue.

The legacy rows (left over from the removed server-side importers) are not
carried over: both tables are dropped and recreated, which also discards
their data.
"""

import uuid

import django.contrib.gis.db.models.fields
import django.contrib.postgres.fields
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("images", "0072_sitesettings_donation_url"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.DeleteModel(name="PreImage"),
        migrations.DeleteModel(name="PreCollection"),
        migrations.CreateModel(
            name="PreCollection",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("name", models.CharField(max_length=200)),
                ("description", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="pre_collections",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "target_collection",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="pre_collection",
                        to="images.collection",
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at"],
            },
        ),
        migrations.CreateModel(
            name="ReviewBatch",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "uuid",
                    models.UUIDField(default=uuid.uuid4, editable=False, unique=True),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("expires_at", models.DateTimeField()),
                ("submitted_at", models.DateTimeField(blank=True, null=True)),
                ("released_at", models.DateTimeField(blank=True, null=True)),
                (
                    "pre_collection",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="batches",
                        to="images.precollection",
                    ),
                ),
                (
                    "reviewer",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="review_batches",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name_plural": "review batches",
                "ordering": ["-created_at"],
            },
        ),
        migrations.CreateModel(
            name="PreImage",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "uuid",
                    models.UUIDField(default=uuid.uuid4, editable=False, unique=True),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[("uploading", "Uploading"), ("ready", "Ready")],
                        default="uploading",
                        max_length=20,
                    ),
                ),
                (
                    "upload_expires_at",
                    models.DateTimeField(
                        blank=True,
                        help_text="An upload slot still uploading after this is "
                        "deleted; renewing the slot pushes it back",
                        null=True,
                    ),
                ),
                (
                    "content_type",
                    models.CharField(default="image/jpeg", max_length=100),
                ),
                ("r2_key", models.CharField(max_length=500)),
                (
                    "permalink",
                    models.URLField(help_text="Public URL of the staged original"),
                ),
                (
                    "thumbnail",
                    models.URLField(
                        blank=True,
                        help_text="Public URL of the review thumbnail",
                        null=True,
                    ),
                ),
                ("title", models.CharField(blank=True, max_length=500)),
                ("description", models.TextField(blank=True, null=True)),
                (
                    "original_url",
                    models.URLField(
                        blank=True,
                        help_text="Original URL from the source website",
                        null=True,
                    ),
                ),
                (
                    "creator",
                    models.CharField(
                        blank=True,
                        help_text="Creator(s) of the work",
                        max_length=100,
                        null=True,
                    ),
                ),
                (
                    "ref",
                    models.CharField(
                        blank=True,
                        help_text="Source-specific reference",
                        max_length=100,
                        null=True,
                    ),
                ),
                (
                    "original_date",
                    models.CharField(
                        blank=True,
                        help_text="Date information from source",
                        max_length=50,
                    ),
                ),
                (
                    "edtf_date",
                    models.CharField(
                        blank=True, help_text="Date parsed as EDTF", max_length=50
                    ),
                ),
                (
                    "rotation",
                    models.IntegerField(
                        choices=[
                            (0, "None"),
                            (90, "90°"),
                            (180, "180°"),
                            (270, "270°"),
                        ],
                        default=0,
                    ),
                ),
                (
                    "mirror",
                    models.CharField(
                        choices=[
                            ("none", "None"),
                            ("h", "Horizontal"),
                            ("v", "Vertical"),
                        ],
                        default="none",
                        max_length=4,
                    ),
                ),
                (
                    "subject_ids",
                    django.contrib.postgres.fields.ArrayField(
                        base_field=models.IntegerField(),
                        blank=True,
                        default=list,
                        help_text="Subjects to attach on promotion, in order",
                        size=None,
                    ),
                ),
                (
                    "source_point",
                    django.contrib.gis.db.models.fields.PointField(
                        blank=True,
                        help_text="Location hint from source metadata (e.g., embedded coordinates from archive)",
                        null=True,
                        spatial_index=False,
                        srid=4326,
                    ),
                ),
                (
                    "keep",
                    models.BooleanField(
                        default=None,
                        help_text="Null until reviewed; True once kept and queued for promotion",
                        null=True,
                    ),
                ),
                ("decided_at", models.DateTimeField(blank=True, null=True)),
                ("promotion_error", models.TextField(blank=True)),
                (
                    "promotion_attempts",
                    models.PositiveIntegerField(default=0),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "batch",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="images",
                        to="images.reviewbatch",
                    ),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True,
                        help_text="Importer who allocated the upload slot",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="pre_images",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "decided_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="pre_image_decisions",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "license",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="pre_images",
                        to="images.license",
                    ),
                ),
                (
                    "pre_collection",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="images",
                        to="images.precollection",
                    ),
                ),
            ],
            options={
                "ordering": ["id"],
                "indexes": [
                    models.Index(
                        fields=["pre_collection", "keep", "id"],
                        name="preimage_queue_idx",
                    ),
                    models.Index(
                        fields=["status", "upload_expires_at"],
                        name="preimage_status_expires_idx",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="RejectedPreImage",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("ref", models.CharField(blank=True, max_length=100, null=True)),
                ("original_url", models.URLField(blank=True, null=True)),
                ("title", models.CharField(blank=True, max_length=500)),
                ("rejected_at", models.DateTimeField(auto_now_add=True)),
                (
                    "rejected_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="rejected_pre_images",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "target_collection",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="rejected_pre_images",
                        to="images.collection",
                    ),
                ),
            ],
            options={
                "ordering": ["-rejected_at"],
                "indexes": [
                    models.Index(
                        fields=["target_collection", "ref"],
                        name="rejectedpreimage_ref_idx",
                    ),
                    models.Index(
                        fields=["target_collection", "original_url"],
                        name="rejectedpreimage_url_idx",
                    ),
                ],
            },
        ),
    ]
