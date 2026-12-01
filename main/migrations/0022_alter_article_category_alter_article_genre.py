from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("main", "0021_comment_parent"),
    ]

    operations = [
        migrations.AlterField(
            model_name="article",
            name="category",
            field=models.CharField(
                choices=[
                    ("piano", "ピアノ"),
                    ("vocal", "ヴォーカル"),
                    ("trumpet", "トランペット"),
                    ("saxophone", "サキソフォン"),
                    ("guitar", "ギター"),
                    ("bigband", "ビッグバンド"),
                    ("winds_other", "管楽器・その他"),
                    ("vibraphone", "ヴィブラフォン"),
                    ("bass", "ベース"),
                    ("drums", "ドラムス"),
                    ("other", "その他"),
                ],
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name="article",
            name="genre",
            field=models.CharField(
                choices=[
                    ("swing", "スウィング"),
                    ("bebop", "ビバップ"),
                    ("hard_bop", "ハード・バップ"),
                    ("modal", "モード・ジャズ"),
                    ("free", "フリー・ジャズ"),
                    ("smooth", "スムース・ジャズ"),
                    ("fusion", "フュージョン"),
                    ("acid", "アシッド・ジャズ"),
                    ("bossa_nova", "ボサノヴァ"),
                    ("other", "その他"),
                ],
                max_length=20,
            ),
        ),
    ]
