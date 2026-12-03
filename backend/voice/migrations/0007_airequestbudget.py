from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("voice", "0006_demoride_owner")]

    operations = [
        migrations.CreateModel(
            name="AIRequestBudget",
            fields=[
                ("id", models.UUIDField(primary_key=True, serialize=False)),
                ("maximum", models.PositiveIntegerField()),
                ("used", models.PositiveIntegerField(default=0)),
                ("limits", models.JSONField(default=dict)),
                ("attempts", models.JSONField(default=dict)),
                ("closed", models.BooleanField(default=False)),
            ],
        ),
    ]
