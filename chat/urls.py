from django.urls import path

from . import api, owner, views

app_name = "chat"

urlpatterns = [
    path("", views.room, name="room"),
    path("api/messages/", api.messages, name="api_messages"),
    path("api/room-key/", api.room_key, name="api_room_key"),
    path("api/settings/", api.room_settings, name="api_settings"),
    path("api/owner/", owner.owner, name="api_owner"),
    path("backup/", owner.backup, name="backup"),
]
