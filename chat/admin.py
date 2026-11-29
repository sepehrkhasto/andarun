from django.contrib import admin

from .models import RoomSettings

# Messages and room keys are not in the admin on purpose: they are
# ciphertext, and nothing useful can be done with them there.


@admin.register(RoomSettings)
class RoomSettingsAdmin(admin.ModelAdmin):
    list_display = ("__str__", "retention_days")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        RoomSettings.load()  # make sure the single row exists
        return super().get_queryset(request)
