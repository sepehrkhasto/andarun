from django.urls import path

from . import api, views

app_name = "chat"

urlpatterns = [
    path("", views.room, name="room"),
    path("api/messages/", api.messages, name="api_messages"),
    path("api/room-key/", api.room_key, name="api_room_key"),
    path("api/settings/", api.room_settings, name="api_settings"),
]
