from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("main", "0024_artist_article_artists"),
    ]

    operations = [
        migrations.AddField(
            model_name="artist",
            name="english_name",
            field=models.CharField(
                max_length=100,
                blank=True,
                default=""
            ),
        ),
        migrations.AddField(
            model_name="artist",
            name="aliases",
            field=models.TextField(
                blank=True,
                default=""
            ),
        ),
    ]
