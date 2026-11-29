import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Step 3 of 3: the link is now required; the old one-row settings go away
    (their only value, the retention period, moved to the room)."""

    dependencies = [("chat", "0004_move_data_to_first_room")]

    operations = [
        migrations.AlterField(
            model_name="roomkey",
            name="room",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="keys", to="chat.room"),
        ),
        migrations.AlterField(
            model_name="message",
            name="room",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="messages", to="chat.room"),
        ),
        migrations.AddIndex(
            model_name="message",
            index=models.Index(fields=["room", "id"], name="chat_messag_room_id_12c833_idx"),
        ),
        migrations.DeleteModel(name="RoomSettings"),
    ]
