from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("maps", "0010_maplayer_image_handler"),
    ]

    operations = [
        migrations.AddField(
            model_name="maplayer",
            name="date_filtered",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "Time-enabled style, such as OpenHistoricalMap: its features "
                    "are filtered to the map date chosen on the time slider. Only "
                    "applies to MapLibre Style layers."
                ),
            ),
        ),
    ]
