from django.urls import path

from . import api, owner, pwa, views

app_name = "chat"

urlpatterns = [
    path("", views.room, name="room"),
    path("api/rooms/", api.rooms, name="api_rooms"),
    path("api/rooms/<int:room_id>/messages/", api.messages, name="api_messages"),
    path("api/rooms/<int:room_id>/key/", api.room_key, name="api_room_key"),
    path("api/rooms/<int:room_id>/settings/", api.room_settings, name="api_settings"),
    path("api/rooms/<int:room_id>/photo/", api.room_photo, name="api_photo"),
    path("api/me/", api.me, name="api_me"),
    path("api/owner/", owner.owner, name="api_owner"),
    path("backup/", owner.backup, name="backup"),
    path("manifest.webmanifest", pwa.manifest, name="manifest"),
    path("sw.js", pwa.service_worker, name="service_worker"),
]
