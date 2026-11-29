from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("accounts", "0003_ratelimit")]

    operations = [
        migrations.AddField(
            model_name="user",
            name="color",
            field=models.CharField(blank=True, default="", max_length=7),
        ),
    ]
