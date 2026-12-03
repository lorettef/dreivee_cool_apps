from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("voice", "0005_demo_driver_preferences")]

    operations = [
        migrations.AddField(
            model_name="demoride",
            name="owner",
            field=models.UUIDField(editable=False, null=True),
        ),
    ]
