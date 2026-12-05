import django.contrib.gis.db.models.fields
import django.db.models.expressions
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("maps", "0012_seed_openhistoricalmap"),
    ]

    operations = [
        migrations.AddField(
            model_name="maplayer",
            name="polygon_area",
            field=models.GeneratedField(
                db_persist=True,
                expression=django.db.models.expressions.Func(
                    django.db.models.expressions.Func(
                        "polygon",
                        function="geography",
                        output_field=django.contrib.gis.db.models.fields.PolygonField(
                            geography=True
                        ),
                    ),
                    function="ST_Area",
                    output_field=models.FloatField(),
                ),
                output_field=models.FloatField(),
            ),
        ),
    ]
