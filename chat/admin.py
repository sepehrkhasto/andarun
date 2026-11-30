from django.contrib import admin

from .models import AccountKey, Room

# Messages and room keys are not in the admin on purpose: they are
# ciphertext, and nothing useful can be done with them there.


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "member_count", "retention_days", "auto_join", "created_at")
    list_filter = ("kind", "auto_join")
    search_fields = ("name",)
    filter_horizontal = ("members",)
    # the photo is ciphertext: nothing to edit there
    exclude = ("photo_iv", "photo_ciphertext")

    @admin.display(description="اعضا")
    def member_count(self, room):
        return room.members.count()


@admin.register(AccountKey)
class AccountKeyAdmin(admin.ModelAdmin):
    """Deleting a key lets its owner make a new one (their old private chats and saved
    messages can no longer be read: the old key is gone for good)."""
    list_display = ("user", "created_at")
    readonly_fields = ("user", "public_key", "salt", "iterations", "wrap_iv", "wrapped_private", "created_at")

    def has_add_permission(self, request):
        return False
