from django.db import migrations

OHM_SLUG = "ohm"


def seed_openhistoricalmap(apps, schema_editor):
    MapLayer = apps.get_model("maps", "MapLayer")
    if MapLayer.objects.filter(collection__isnull=True, slug=OHM_SLUG).exists():
        return
    MapLayer.objects.create(
        name="OpenHistoricalMap",
        slug=OHM_SLUG,
        type="style",
        url="https://www.openhistoricalmap.org/map-styles/main/main.json",
        date_filtered=True,
        source_link="https://www.openhistoricalmap.org/",
        attribution=(
            '<a href="https://www.openhistoricalmap.org/copyright">'
            "OpenHistoricalMap</a> contributors"
        ),
        is_default=False,
        order=2,
        collection=None,
    )


def remove_openhistoricalmap(apps, schema_editor):
    MapLayer = apps.get_model("maps", "MapLayer")
    MapLayer.objects.filter(collection__isnull=True, slug=OHM_SLUG).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("maps", "0011_maplayer_date_filtered"),
    ]

    operations = [
        migrations.RunPython(seed_openhistoricalmap, remove_openhistoricalmap),
    ]
