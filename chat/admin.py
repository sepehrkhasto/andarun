from django.contrib import admin

from .models import Room

# Messages and room keys are not in the admin on purpose: they are
# ciphertext, and nothing useful can be done with them there.


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    list_display = ("name", "member_count", "retention_days", "auto_join", "created_at")
    list_filter = ("auto_join",)
    search_fields = ("name",)
    filter_horizontal = ("members",)
    # the photo is ciphertext: nothing to edit there
    exclude = ("photo_iv", "photo_ciphertext")

    @admin.display(description="اعضا")
    def member_count(self, room):
        return room.members.count()
