from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("images", "0071_collectioncontributorstats"),
    ]

    operations = [
        migrations.AddField(
            model_name="sitesettings",
            name="donation_url",
            field=models.URLField(
                blank=True,
                help_text=(
                    "External donation page that /donate redirects to. Leave "
                    "empty and /donate returns 404."
                ),
            ),
        ),
    ]
