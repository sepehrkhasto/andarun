import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    """Step 1 of 3: the Room table and a nullable link from keys and messages."""

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("chat", "0002_unique_message_iv"),
    ]

    operations = [
        migrations.CreateModel(
            name="Room",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=60)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("auto_join", models.BooleanField(default=False)),
                ("retention_days", models.PositiveSmallIntegerField(blank=True, default=7, null=True)),
                ("photo_iv", models.CharField(blank=True, default="", max_length=16)),
                ("photo_ciphertext", models.TextField(blank=True, default="")),
                ("members", models.ManyToManyField(blank=True, related_name="rooms", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.AddField(
            model_name="roomkey",
            name="room",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name="keys", to="chat.room"),
        ),
        migrations.AddField(
            model_name="message",
            name="room",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name="messages", to="chat.room"),
        ),
    ]
