from django.urls import path

from . import api, channels, owner, pwa, views

app_name = "chat"

urlpatterns = [
    path("", views.room, name="room"),
    path("api/rooms/", api.rooms, name="api_rooms"),
    path("api/rooms/<int:room_id>/messages/", api.messages, name="api_messages"),
    path("api/rooms/<int:room_id>/key/", api.room_key, name="api_room_key"),
    path("api/rooms/<int:room_id>/settings/", api.room_settings, name="api_settings"),
    path("api/rooms/<int:room_id>/members/", api.room_members, name="api_members"),
    path("api/rooms/<int:room_id>/photo/", api.room_photo, name="api_photo"),
    path("api/rooms/<int:room_id>/member-photos/", api.member_photos, name="api_member_photos"),
    path("api/me/", api.me, name="api_me"),
    path("api/account-key/", api.account_key, name="api_account_key"),
    path("api/user-key/", api.user_key, name="api_user_key"),
    path("api/groups/", api.groups, name="api_groups"),
    path("api/people/", api.people, name="api_people"),
    path("api/requests/", api.chat_requests, name="api_requests"),
    path("api/dm/", api.dm, name="api_dm"),
    path("api/saved/", api.saved, name="api_saved"),
    path("api/channels/tehran/", channels.tehran, name="api_channel_tehran"),
    path("api/channels/market/", channels.market, name="api_channel_market"),
    path("api/channels/escape/", channels.escape_rooms, name="api_channel_escape"),
    path("api/owner/", owner.owner, name="api_owner"),
    path("backup/", owner.backup, name="backup"),
    path("manifest.webmanifest", pwa.manifest, name="manifest"),
    path("sw.js", pwa.service_worker, name="service_worker"),
]
