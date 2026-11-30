import base64
import json
import os
import tempfile
from datetime import timedelta

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts import ratelimit
from accounts.invites import hash_code
from accounts.models import Invite, User

from . import models
from .models import AccountKey, ChatRequest, KeyShare, MemberPhoto, Message, Room, RoomKey

PASSWORD = "a-long-Test-passphrase-42"
ROOMS = reverse("chat:api_rooms")
OWNER = reverse("chat:api_owner")
BACKUP = reverse("chat:backup")
ME = reverse("chat:api_me")


def url(name, room):
    return reverse(f"chat:{name}", args=[room.id])


def b64(n):
    return base64.b64encode(os.urandom(n)).decode()


def share(name):
    return {"username": name, "iv": b64(12), "ciphertext": b64(48)}


def key_payload(**extra):
    return {"salt": b64(16), "iterations": 600_000, "check_iv": b64(12),
            "check_ciphertext": b64(48), **extra}


class RoomTestCase(TestCase):
    def setUp(self):
        ratelimit._local_counters.clear()   # the poll limiter lives in memory, not in the test database
        models._purge["at"] = 0.0
        models.invalidate_room_state()
        Room.objects.all().delete()     # the migration made a first room; the tests build their own
        self.owner = User.objects.create_user("owner", PASSWORD, is_staff=True)
        self.ali = User.objects.create_user("ali", PASSWORD)
        self.bob = User.objects.create_user("bob", PASSWORD)
        self.room = Room.objects.create(name="main", retention_days=7, owner=self.owner)
        self.room.members.set([self.owner, self.ali])      # bob is not a member
        self.key = RoomKey.objects.create(room=self.room, **key_payload())
        self.client.force_login(self.ali)
        self.messages = url("api_messages", self.room)
        self.key_url = url("api_room_key", self.room)
        self.settings_url = url("api_settings", self.room)
        self.photo_url = url("api_photo", self.room)

    def as_owner(self):
        client = Client()
        client.force_login(self.owner)
        return client

    def post_json(self, address, data, client=None):
        return (client or self.client).post(address, json.dumps(data), content_type="application/json")

    def send(self, size=256, room=None, key=None, **extra):
        room = room or self.room
        key = key or self.key
        data = {"key_id": key.id, "iv": b64(12), "ciphertext": b64(size + 16), **extra}
        return self.post_json(url("api_messages", room), data)


class ChatApiTests(RoomTestCase):
    def test_needs_login(self):
        self.assertEqual(Client().get(self.messages).status_code, 401)
        self.assertEqual(Client().get(self.key_url).status_code, 401)
        self.assertEqual(Client().get(ROOMS).status_code, 401)

    def test_csrf_is_required(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.ali)
        self.assertEqual(client.post(self.messages, "{}", content_type="application/json").status_code, 403)

    def test_send_and_poll(self):
        self.assertEqual(self.send().status_code, 201)
        self.assertEqual(self.send(512).status_code, 201)
        data = self.client.get(self.messages).json()
        self.assertEqual(data["key_id"], self.key.id)
        self.assertEqual([m["sender"] for m in data["messages"]], ["ali", "ali"])
        first = data["messages"][0]["id"]
        newer = self.client.get(self.messages, {"after": first}).json()["messages"]
        self.assertEqual(len(newer), 1)
        self.assertEqual(self.client.get(self.messages)["Cache-Control"].count("no-store"), 1)

    def test_retried_send_is_not_stored_twice(self):
        data = {"key_id": self.key.id, "iv": b64(12), "ciphertext": b64(272)}
        first = self.post_json(self.messages, data)
        again = self.post_json(self.messages, data)          # the browser never got the first answer
        self.assertEqual(first.status_code, 201)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(first.json()["id"], again.json()["id"])
        self.assertEqual(Message.objects.count(), 1)

    def test_reused_iv_is_refused(self):
        iv = b64(12)
        self.assertEqual(self.send(iv=iv).status_code, 201)
        self.assertEqual(self.send(iv=iv).status_code, 400)       # same IV, other bytes: nonce reuse
        data = {"key_id": self.key.id, "iv": iv, "ciphertext": Message.objects.get().ciphertext}
        self.assertEqual(self.post_json(self.messages, data, client=self.as_owner()).status_code, 400)   # not the sender
        self.assertEqual(Message.objects.count(), 1)

    def test_pagination(self):
        Message.objects.bulk_create(
            Message(room=self.room, sender=self.ali, iv=b64(12), ciphertext=b64(272)) for _ in range(105)
        )
        data = self.client.get(self.messages).json()
        self.assertEqual(len(data["messages"]), 100)
        self.assertTrue(data["has_more"])

    def test_rejects_bad_input(self):
        self.assertEqual(self.send(size=100).status_code, 400)        # not padded
        self.assertEqual(self.send(size=8192).status_code, 400)       # too large
        self.assertEqual(self.send(iv=b64(16)).status_code, 400)      # wrong IV size
        self.assertEqual(self.send(iv="not base64!").status_code, 400)
        self.assertEqual(self.post_json(self.messages, {"key_id": 999, "iv": b64(12), "ciphertext": b64(272)}).status_code, 409)
        self.assertEqual(self.client.get(self.messages, {"after": "x"}).status_code, 400)
        self.assertEqual(Message.objects.count(), 0)

    def old_message(self, days):
        message = Message.objects.create(room=self.room, sender=self.ali, iv=b64(12), ciphertext=b64(272))
        Message.objects.filter(pk=message.pk).update(created_at=timezone.now() - timedelta(days=days))
        return message

    def test_default_retention_is_seven_days(self):
        self.assertEqual(self.client.get(self.settings_url).json()["retention_days"], 7)

    def test_old_messages_are_hidden_and_purged(self):
        old = self.old_message(days=8)
        self.assertEqual(self.client.get(self.messages).json()["messages"], [])
        models._purge["at"] = 0.0      # the purge on send runs at most once a minute
        self.send()
        self.assertFalse(Message.objects.filter(pk=old.pk).exists())

    def test_purge_on_send_is_throttled(self):
        old = self.old_message(days=8)
        models._purge["at"] = 0.0
        self.send()
        self.assertFalse(Message.objects.filter(pk=old.pk).exists())
        again = self.old_message(days=8)
        self.send()                    # within a minute: no second purge...
        self.assertTrue(Message.objects.filter(pk=again.pk).exists())
        ids = [m["id"] for m in self.client.get(self.messages).json()["messages"]]
        self.assertNotIn(again.id, ids)   # ...but it stays hidden

    def test_tail_and_before_page_through_history(self):
        ids = [self.send().json()["id"] for _ in range(7)]
        first = self.client.get(self.messages + "?tail=3").json()
        self.assertEqual([m["id"] for m in first["messages"]], ids[-3:])
        self.assertTrue(first["has_older"])
        second = self.client.get(f"{self.messages}?before={ids[-3]}&tail=3").json()
        self.assertEqual([m["id"] for m in second["messages"]], ids[-6:-3])
        last = self.client.get(f"{self.messages}?before={ids[-6]}").json()
        self.assertEqual([m["id"] for m in last["messages"]], ids[:1])
        self.assertFalse(last["has_older"])
        for bad in ("tail=0", "tail=101", "tail=x", "before=0", "before=x"):
            self.assertEqual(self.client.get(f"{self.messages}?{bad}").status_code, 400, bad)

    def test_poll_does_not_write_to_the_database(self):
        self.client.get(self.messages)
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.client.get(self.messages).status_code, 200)
        writes = [q for q in queries.captured_queries
                  if q["sql"].split()[0] in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual(writes, [])

    def test_poll_flood_is_limited(self):
        for _ in range(120):
            self.assertEqual(self.client.get(self.messages).status_code, 200)
        self.assertEqual(self.client.get(self.messages).status_code, 429)

    def test_only_the_group_owner_sets_a_new_key(self):
        proof = {"check_iv": b64(12), "check_ciphertext": b64(48)}
        payload = {**proof, "shares": [share("owner"), share("ali")]}
        self.assertEqual(self.post_json(self.key_url, payload).status_code, 403)

    def test_new_group_key_clears_messages_and_photo(self):
        for user in (self.owner, self.ali):
            AccountKey.objects.create(user=user, **account_key_payload(public_key=b64(65)))
        self.send()
        Room.objects.filter(pk=self.room.pk).update(photo_iv=b64(12), photo_ciphertext=b64(100))
        payload = {"check_iv": b64(12), "check_ciphertext": b64(48), "shares": [share("owner"), share("ali")]}
        response = self.post_json(self.key_url, payload, client=self.as_owner())
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Message.objects.count(), 0)
        self.assertEqual(RoomKey.objects.filter(room=self.room).count(), 1)
        self.room.refresh_from_db()
        self.assertEqual(self.room.photo_ciphertext, "")
        mine = self.as_owner().get(self.key_url).json()
        self.assertEqual((mine["key_id"], mine["share"]["from"]), (response.json()["key_id"], "owner"))

    def test_new_key_needs_one_share_per_remaining_member(self):
        for user in (self.owner, self.ali):
            AccountKey.objects.create(user=user, **account_key_payload(public_key=b64(65)))
        proof = {"check_iv": b64(12), "check_ciphertext": b64(48)}
        owner = self.as_owner()
        for shares in ([share("owner")], [share("owner"), share("ali"), share("bob")], [share("owner"), share("owner")]):
            self.assertEqual(self.post_json(self.key_url, {**proof, "shares": shares}, client=owner).status_code, 400)
        # removing ali: only the owner is left to lock the key for
        removed = self.post_json(self.key_url, {**proof, "shares": [share("owner")], "remove": ["ali"]}, client=owner)
        self.assertEqual(removed.status_code, 201)
        self.assertEqual(set(self.room.members.all()), {self.owner})
        self.assertEqual(self.client.get(self.messages).status_code, 404)

    def test_secure_delete_is_on(self):
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA secure_delete")
            self.assertEqual(cursor.fetchone()[0], 1)

    def test_only_staff_changes_retention(self):
        self.assertEqual(self.post_json(self.settings_url, {"retention_days": 1}).status_code, 403)
        self.assertFalse(self.client.get(self.settings_url).json()["can_edit"])

    def test_shorter_retention_purges_at_once(self):
        old = self.old_message(days=3)
        response = self.post_json(self.settings_url, {"retention_days": 1}, client=self.as_owner())
        self.assertEqual(response.json()["retention_days"], 1)
        self.assertFalse(Message.objects.filter(pk=old.pk).exists())

    def test_keep_forever(self):
        old = self.old_message(days=400)
        Room.objects.filter(pk=self.room.pk).update(retention_days=None)
        self.send()
        self.assertTrue(Message.objects.filter(pk=old.pk).exists())

    def test_retention_rejects_other_values(self):
        for bad in (5, "7", True, -1):
            response = self.post_json(self.settings_url, {"retention_days": bad}, client=self.as_owner())
            self.assertEqual(response.status_code, 400, bad)

    def test_room_key_before_setup(self):
        RoomKey.objects.all().delete()
        self.assertEqual(self.client.get(self.key_url).json(), {"key_id": None})


class RoomAccessTests(RoomTestCase):
    def test_non_member_sees_nothing_and_gets_404(self):
        self.client.force_login(self.bob)
        for address in (self.messages, self.key_url, self.settings_url, self.photo_url):
            self.assertEqual(self.client.get(address).status_code, 404, address)
        self.assertEqual(self.send().status_code, 404)
        self.assertEqual(self.client.get(ROOMS).json()["rooms"], [])

    def test_rooms_have_separate_keys_and_messages(self):
        other = Room.objects.create(name="other")
        other.members.set([self.ali, self.owner])
        other_key = RoomKey.objects.create(room=other, **key_payload())
        self.assertNotEqual(other_key.id, self.key.id)
        self.assertEqual(self.send().status_code, 201)
        self.assertEqual(self.send(room=other, key=other_key).status_code, 201)
        # a key of one room does not work in the other
        self.assertEqual(self.send(room=other).status_code, 409)
        self.assertEqual(len(self.client.get(self.messages).json()["messages"]), 1)
        self.assertEqual(len(self.client.get(url("api_messages", other)).json()["messages"]), 1)
        # changing one room's password leaves the other room alone
        self.post_json(self.key_url, key_payload(), client=self.as_owner())
        self.assertEqual(Message.objects.filter(room=other).count(), 1)
        self.assertEqual(RoomKey.objects.filter(room=other).count(), 1)

    def test_rooms_list(self):
        self.send()
        row = self.client.get(ROOMS).json()["rooms"][0]
        self.assertEqual(row["name"], "main")
        self.assertTrue(row["has_key"])
        self.assertEqual(row["last_id"], Message.objects.get().id)

    def test_new_members_join_auto_join_rooms(self):
        self.room.auto_join = True
        self.room.save()
        other = Room.objects.create(name="private")
        newcomer = User.objects.create_user("newbie", PASSWORD)
        self.assertEqual(list(newcomer.rooms.all()), [self.room])
        self.assertNotIn(newcomer, other.members.all())


class PurgeTests(RoomTestCase):
    def test_purge_erases_only_own_message_and_stores_the_notice(self):
        mine = Message.objects.create(room=self.room, sender=self.ali, iv=b64(12), ciphertext=b64(272))
        theirs = Message.objects.create(room=self.room, sender=self.owner, iv=b64(12), ciphertext=b64(272))
        self.assertEqual(self.send(purge=mine.id).status_code, 201)
        self.assertFalse(Message.objects.filter(pk=mine.id).exists())
        self.assertEqual(Message.objects.count(), 2)            # the owner's message and the new notice
        self.assertEqual(self.send(purge=theirs.id).status_code, 201)
        self.assertTrue(Message.objects.filter(pk=theirs.id).exists())     # not his to erase

    def test_purge_cannot_reach_another_room(self):
        other = Room.objects.create(name="other")
        other.members.set([self.ali])
        elsewhere = Message.objects.create(room=other, sender=self.ali, iv=b64(12), ciphertext=b64(272))
        self.assertEqual(self.send(purge=elsewhere.id).status_code, 201)
        self.assertTrue(Message.objects.filter(pk=elsewhere.id).exists())

    def test_purge_must_be_a_number(self):
        self.assertEqual(self.send(purge="1").status_code, 400)
        self.assertEqual(self.send(purge=True).status_code, 400)

    def test_retry_with_purge_is_safe(self):
        mine = Message.objects.create(room=self.room, sender=self.ali, iv=b64(12), ciphertext=b64(272))
        data = {"key_id": self.key.id, "iv": b64(12), "ciphertext": b64(272), "purge": mine.id}
        self.assertEqual(self.post_json(self.messages, data).status_code, 201)
        self.assertEqual(self.post_json(self.messages, data).status_code, 200)
        self.assertEqual(Message.objects.count(), 1)


class RoomDetailsTests(RoomTestCase):
    def test_owner_renames_room(self):
        self.assertEqual(self.post_json(self.settings_url, {"name": "x"}).status_code, 403)
        response = self.post_json(self.settings_url, {"name": "  دوستان  "}, client=self.as_owner())
        self.assertEqual(response.json()["name"], "دوستان")
        for bad in ("", "a" * 61, "two\nlines", 5):
            self.assertEqual(self.post_json(self.settings_url, {"name": bad}, client=self.as_owner()).status_code, 400, bad)

    def test_settings_list_members_with_colors(self):
        User.objects.filter(pk=self.ali.pk).update(color="#112233")
        members = {m["username"]: m["color"] for m in self.client.get(self.settings_url).json()["members"]}
        self.assertEqual(members, {"owner": "", "ali": "#112233"})

    def test_photo_roundtrip_and_limits(self):
        self.assertEqual(self.client.get(self.photo_url).json(), {"key_id": None})
        payload = {"key_id": self.key.id, "iv": b64(12), "ciphertext": b64(2000)}
        self.assertEqual(self.post_json(self.photo_url, payload).status_code, 403)           # members cannot
        self.assertEqual(self.post_json(self.photo_url, payload, client=self.as_owner()).status_code, 201)
        got = self.client.get(self.photo_url).json()
        self.assertEqual((got["iv"], got["ciphertext"], got["key_id"]), (payload["iv"], payload["ciphertext"], self.key.id))
        self.assertEqual(self.client.get(self.settings_url).json()["photo_tag"], payload["iv"])
        too_big = {**payload, "ciphertext": b64(70_000)}
        self.assertEqual(self.post_json(self.photo_url, too_big, client=self.as_owner()).status_code, 400)
        stale = {**payload, "key_id": self.key.id + 99}
        self.assertEqual(self.post_json(self.photo_url, stale, client=self.as_owner()).status_code, 409)
        self.assertEqual(self.post_json(self.photo_url, {"clear": True}, client=self.as_owner()).status_code, 200)
        self.assertEqual(self.client.get(self.photo_url).json(), {"key_id": None})

    def test_profile_color(self):
        self.assertEqual(self.post_json(ME, {"color": "#0A6E7D"}).json(), {"color": "#0a6e7d"})
        self.ali.refresh_from_db()
        self.assertEqual(self.ali.color, "#0a6e7d")
        self.assertEqual(self.post_json(ME, {"color": ""}).json(), {"color": ""})
        for bad in ("red", "#12345", "#gggggg", "javascript:1", 5, "#0a6e7d; x"):
            self.assertEqual(self.post_json(ME, {"color": bad}).status_code, 400, bad)


class OwnerToolsTests(RoomTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)

    def act(self, data, client=None):
        return (client or self.client).post(OWNER, json.dumps(data), content_type="application/json")

    def test_members_cannot_use_owner_tools(self):
        self.client.force_login(self.ali)
        self.assertEqual(self.client.get(OWNER).status_code, 403)
        self.assertEqual(self.act({"action": "invite"}).status_code, 403)
        self.assertEqual(self.client.post(BACKUP).status_code, 403)
        self.assertEqual(Client().get(OWNER).status_code, 401)

    def test_invite_code_is_shown_once(self):
        response = self.act({"action": "invite", "hours": 24})
        self.assertEqual(response.status_code, 200)
        code = response.json()["code"]
        self.assertEqual(Invite.objects.get().code_hash, hash_code(code))
        self.assertEqual(len(response.json()["invites"]), 1)
        self.assertNotIn(code, self.client.get(OWNER).content.decode())

    def test_invite_refused_when_full(self):
        with override_settings(ROOM_MAX_MEMBERS=3):
            self.assertEqual(self.act({"action": "invite"}).status_code, 400)

    def test_revoke_invite(self):
        self.act({"action": "invite"})
        invite_id = self.client.get(OWNER).json()["invites"][0]["id"]
        self.assertEqual(self.act({"action": "revoke_invite", "id": invite_id}).status_code, 200)
        self.assertEqual(self.client.get(OWNER).json()["invites"], [])
        self.assertEqual(self.act({"action": "revoke_invite", "id": invite_id}).status_code, 404)

    def test_deactivate_blocks_login_and_keeps_messages(self):
        Message.objects.create(room=self.room, sender=self.ali, iv=b64(12), ciphertext=b64(272))
        self.assertEqual(self.act({"action": "deactivate", "id": self.ali.id}).status_code, 200)
        self.ali.refresh_from_db()
        self.assertFalse(self.ali.is_active)
        self.assertEqual(Message.objects.count(), 1)
        self.assertFalse(Client().login(username="ali", password=PASSWORD))
        self.assertEqual(self.act({"action": "activate", "id": self.ali.id}).status_code, 200)

    def test_owner_account_is_protected(self):
        self.assertEqual(self.act({"action": "deactivate", "id": self.owner.id}).status_code, 400)

    def test_backup_restore_roundtrip(self):
        User.objects.filter(pk=self.ali.pk).update(color="#abcdef")
        self.room.auto_join = True
        self.room.save()
        KeyShare.objects.create(key=self.key, user=self.ali, sender=self.owner, iv=b64(12), ciphertext=b64(48))
        ChatRequest.objects.create(sender=self.ali, receiver=self.bob)
        other = Room.objects.create(name="second")
        other.members.set([self.owner])
        m1 = Message.objects.create(room=self.room, sender=self.ali, iv=b64(12), ciphertext=b64(272))
        m2 = Message.objects.create(room=other, sender=self.owner, iv=b64(12), ciphertext=b64(272))
        response = self.client.post(BACKUP)
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn("no-store", response["Cache-Control"])
        with tempfile.NamedTemporaryFile("wb", suffix=".json", delete=False) as handle:
            handle.write(response.content)
        before = {(m.id, m.room.name, m.iv, m.ciphertext, m.created_at) for m in (m1, m2)}
        # a database with data refuses a restore unless told to replace it
        with self.assertRaises(CommandError):
            call_command("restore_backup", handle.name)
        call_command("restore_backup", handle.name, "--replace")
        after = {(m.id, m.room.name, m.iv, m.ciphertext, m.created_at) for m in Message.objects.select_related("room")}
        self.assertEqual(after, before)
        ali = User.objects.get(username="ali")
        self.assertTrue(ali.check_password(PASSWORD))
        self.assertEqual(ali.color, "#abcdef")
        self.assertTrue(User.objects.get(username="owner").is_staff)
        main = Room.objects.get(name="main")
        self.assertTrue(main.auto_join)
        self.assertEqual({u.username for u in main.members.all()}, {"owner", "ali"})
        self.assertEqual(RoomKey.objects.filter(room=main).count(), 1)
        self.assertEqual(RoomKey.objects.filter(room=Room.objects.get(name="second")).count(), 0)
        self.assertEqual(main.owner.username, "owner")
        self.assertEqual(KeyShare.objects.get().user.username, "ali")
        self.assertEqual(ChatRequest.objects.get().receiver.username, "bob")
        os.unlink(handle.name)

    def test_backup_needs_post(self):
        self.assertEqual(self.client.get(BACKUP).status_code, 405)


class PwaTests(RoomTestCase):
    def test_manifest_and_worker(self):
        manifest = self.client.get(reverse("chat:manifest"))
        self.assertEqual(manifest["Content-Type"], "application/manifest+json")
        data = manifest.json()
        self.assertEqual((data["display"], data["dir"], data["start_url"]), ("standalone", "rtl", "/"))
        self.assertTrue(any(i["purpose"] == "maskable" for i in data["icons"]))
        worker = self.client.get(reverse("chat:service_worker"))
        self.assertEqual(worker["Content-Type"].split(";")[0], "text/javascript")
        self.assertEqual(worker["Service-Worker-Allowed"], "/")
        self.assertIn("no-cache", worker["Cache-Control"])
        body = worker.content.decode()
        # the worker keeps copies of static files only, never pages or the API
        self.assertIn("startsWith(STATIC)", body)
        self.assertNotIn("/api/", body)

    def test_room_page_policy_allows_only_the_worker_policy(self):
        response = self.client.get(reverse("chat:room"))
        policy = response["Content-Security-Policy"]
        self.assertIn("trusted-types andarun-sw", policy)
        self.assertIn("require-trusted-types-for 'script'", policy)
        self.assertIn("manifest-src 'self'", policy)
        self.assertNotIn("unsafe-inline", policy)


def account_key_payload(**over):
    return {"public_key": b64(65), "salt": b64(16), "iterations": 600000, "wrap_iv": b64(12),
            "wrapped_private": b64(170), **over}


class PrivateHelpers(RoomTestCase):
    """Shared set-up for the tests about accounts keys, private chats and groups."""

    def setUp(self):
        super().setUp()
        self.account_url = reverse("chat:api_account_key")
        self.dm_url = reverse("chat:api_dm")
        self.saved_url = reverse("chat:api_saved")
        self.requests_url = reverse("chat:api_requests")
        self.people_url = reverse("chat:api_people")
        self.groups_url = reverse("chat:api_groups")

    def ask(self, action, username, client=None):
        return self.post_json(self.requests_url, {"action": action, "username": username}, client=client)

    def new_dm(self):
        """ali asks owner, owner accepts: the id of their private chat."""
        self.ask("send", "owner")
        return self.ask("accept", "ali", client=self.as_owner()).json()["id"]

    def give_keys(self, *users):
        for user in users:
            AccountKey.objects.get_or_create(user=user, defaults=account_key_payload(public_key=b64(65)))


class PrivateChatTests(PrivateHelpers):
    """Account keys, private chats (two people), saved messages and profile photos."""

    # --- account key
    def test_account_key_is_made_once(self):
        self.assertEqual(self.client.get(self.account_url).json(), {"exists": False})
        made = self.post_json(self.account_url, account_key_payload())
        self.assertEqual(made.status_code, 201)
        self.assertEqual(self.client.get(self.account_url).json()["public_key"], made.json()["public_key"])
        # a second key would orphan every private chat
        self.assertEqual(self.post_json(self.account_url, account_key_payload()).status_code, 409)

    def test_account_key_is_validated_and_private(self):
        for bad in (account_key_payload(public_key=b64(33)), account_key_payload(iterations=10),
                    account_key_payload(wrap_iv=b64(8)), account_key_payload(wrapped_private=b64(400))):
            self.assertEqual(self.post_json(self.account_url, bad).status_code, 400, bad)
        self.post_json(self.account_url, account_key_payload())
        # the locked private key is only handed to its owner
        other = Client()
        other.force_login(self.owner)
        self.assertEqual(other.get(self.account_url).json(), {"exists": False})
        self.assertEqual(Client().get(self.account_url).status_code, 401)

    def test_every_member_can_read_a_public_key(self):
        AccountKey.objects.create(user=self.bob, **account_key_payload(public_key=b64(65)))
        found = self.client.get(reverse("chat:api_user_key"), {"username": "bob"})
        self.assertEqual(found.status_code, 200)
        self.assertTrue(found.json()["public_key"])
        self.assertEqual(self.client.get(reverse("chat:api_user_key"), {"username": "owner"}).json()["public_key"], None)
        self.assertEqual(self.client.get(reverse("chat:api_user_key"), {"username": "nobody"}).status_code, 404)
        self.assertEqual(Client().get(reverse("chat:api_user_key"), {"username": "bob"}).status_code, 401)

    # --- private chats
    def test_a_private_chat_starts_when_the_request_is_accepted(self):
        self.assertEqual(self.post_json(self.dm_url, {"username": "owner"}).status_code, 404)    # no request yet
        self.assertEqual(self.ask("send", "owner").status_code, 201)
        self.assertEqual(self.ask("send", "owner").status_code, 201)       # asking twice changes nothing
        self.assertEqual(ChatRequest.objects.count(), 1)
        self.assertEqual(self.post_json(self.dm_url, {"username": "owner"}).status_code, 404)    # not accepted yet
        incoming = self.as_owner().get(ROOMS).json()["requests"]
        self.assertEqual(incoming, {"incoming": ["ali"], "outgoing": []})
        self.assertEqual(self.client.get(ROOMS).json()["requests"], {"incoming": [], "outgoing": ["owner"]})
        # the one who asked cannot accept their own request
        self.assertEqual(self.ask("accept", "owner").status_code, 404)
        made = self.ask("accept", "ali", client=self.as_owner())
        self.assertEqual(made.status_code, 201)
        self.assertEqual(made.json()["name"], "ali")
        self.assertFalse(ChatRequest.objects.exists())
        opened = self.post_json(self.dm_url, {"username": "owner"})
        self.assertEqual((opened.status_code, opened.json()["id"], opened.json()["name"]), (200, made.json()["id"], "owner"))
        room = Room.objects.get(id=made.json()["id"])
        self.assertEqual((room.kind, room.retention_days), ("dm", Room.DM_RETENTION_DAYS))
        self.assertEqual(set(room.members.all()), {self.ali, self.owner})
        # asking again once there is a chat just returns it
        self.assertEqual(self.ask("send", "owner").json()["id"], room.id)

    def test_declined_and_cancelled_requests_leave_no_chat(self):
        self.ask("send", "owner")
        self.assertEqual(self.ask("decline", "ali", client=self.as_owner()).status_code, 200)
        self.assertFalse(ChatRequest.objects.exists())
        self.ask("send", "owner")
        self.assertEqual(self.ask("cancel", "owner").status_code, 200)
        self.assertFalse(ChatRequest.objects.exists())
        self.assertFalse(Room.objects.filter(kind="dm").exists())

    def test_both_asking_at_once_starts_the_chat(self):
        self.ask("send", "owner")
        made = self.ask("send", "ali", client=self.as_owner())
        self.assertEqual(made.status_code, 201)
        self.assertEqual(Room.objects.filter(kind="dm").count(), 1)
        self.assertFalse(ChatRequest.objects.exists())

    def test_requests_are_checked(self):
        self.assertEqual(self.ask("send", "ali").status_code, 404)        # yourself
        self.assertEqual(self.ask("send", "ghost").status_code, 404)
        self.assertEqual(self.post_json(self.requests_url, {"action": "x", "username": "bob"}).status_code, 400)
        User.objects.filter(pk=self.bob.pk).update(is_active=False)
        self.assertEqual(self.ask("send", "bob").status_code, 404)

    def test_too_many_open_requests(self):
        for i in range(10):
            User.objects.create_user(f"u{i}", PASSWORD)
            self.assertEqual(self.ask("send", f"u{i}").status_code, 201)
        User.objects.create_user("last", PASSWORD)
        self.assertEqual(self.ask("send", "last").status_code, 429)

    def test_people_directory_shows_where_i_stand(self):
        self.give_keys(self.owner)
        data = {p["username"]: p for p in self.client.get(self.people_url).json()["people"]}
        self.assertEqual(set(data), {"owner", "bob"})                     # not me
        self.assertEqual((data["owner"]["state"], data["owner"]["has_key"], data["bob"]["has_key"]), ("none", True, False))
        self.ask("send", "bob")
        self.ask("send", "ali", client=self.as_owner())
        data = {p["username"]: p["state"] for p in self.client.get(self.people_url).json()["people"]}
        self.assertEqual(data, {"owner": "received", "bob": "sent"})
        room_id = self.ask("accept", "owner")
        chat = {p["username"]: p for p in self.client.get(self.people_url).json()["people"]}["owner"]
        self.assertEqual((chat["state"], chat["room"]), ("chat", room_id.json()["id"]))
        self.assertEqual(Client().get(self.people_url).status_code, 401)

    def test_dm_key_proof_is_stored_once_and_messages_work(self):
        room = Room.objects.get(id=self.new_dm())
        key_url = url("api_room_key", room)
        self.assertIsNone(self.client.get(key_url).json()["key_id"])
        proof = {"check_iv": b64(12), "check_ciphertext": b64(40)}
        first = self.post_json(key_url, proof)
        self.assertEqual(first.status_code, 201)
        # the other person opening it at the same moment must not replace the proof
        second = self.post_json(key_url, {"check_iv": b64(12), "check_ciphertext": b64(41)}, client=self.as_owner())
        self.assertEqual((second.status_code, second.json()["key_id"]), (200, first.json()["key_id"]))
        sent = self.post_json(url("api_messages", room), {
            "key_id": first.json()["key_id"], "iv": b64(12), "ciphertext": b64(272)})
        self.assertEqual(sent.status_code, 201)
        # "rekey" (someone's key pair changed) starts the chat over and drops the old messages
        again = self.post_json(key_url, {**proof, "rekey": True})
        self.assertEqual(again.status_code, 201)
        self.assertEqual(Message.objects.filter(room=room).count(), 0)

    def test_outsiders_cannot_touch_a_private_chat(self):
        room = Room.objects.get(id=self.new_dm())
        intruder = Client()
        intruder.force_login(self.bob)
        for name in ("api_messages", "api_room_key", "api_settings", "api_member_photos"):
            self.assertEqual(intruder.get(url(name, room)).status_code, 404, name)

    def test_private_chats_are_not_group_settings(self):
        room = Room.objects.get(id=self.new_dm())
        owner = self.as_owner()
        settings_url = url("api_settings", room)
        data = owner.get(settings_url).json()
        self.assertEqual((data["kind"], data["name"], data["can_edit"]), ("dm", "ali", False))
        self.assertEqual(self.post_json(settings_url, {"name": "x"}, client=owner).status_code, 403)
        self.assertEqual(self.post_json(url("api_photo", room), {"clear": True}, client=owner).status_code, 403)

    def test_rooms_list_names_and_kinds(self):
        dm_id = self.new_dm()
        saved_id = self.post_json(self.saved_url, {}).json()["id"]
        rows = {r["id"]: r for r in self.client.get(ROOMS).json()["rooms"]}
        self.assertEqual((rows[dm_id]["kind"], rows[dm_id]["name"]), ("dm", "owner"))
        self.assertEqual((rows[saved_id]["kind"], rows[saved_id]["name"]), ("saved", Room.SAVED_NAME))
        self.assertEqual(rows[self.room.id]["kind"], "group")
        # the owner sees the other side's name, and never somebody else's chat
        theirs = {r["id"]: r["name"] for r in self.as_owner().get(ROOMS).json()["rooms"]}
        self.assertEqual(theirs[dm_id], "ali")
        self.assertNotIn(saved_id, theirs)

    def test_owner_tools_do_not_manage_groups(self):
        self.new_dm()
        data = self.as_owner().get(reverse("chat:api_owner")).json()
        self.assertNotIn("rooms", data)
        for action in ("create_room", "set_members", "delete_room"):
            self.assertEqual(self.post_json(reverse("chat:api_owner"), {"action": action}, client=self.as_owner()).status_code, 400)

    # --- saved messages
    def test_saved_messages_are_mine_alone(self):
        made = self.post_json(self.saved_url, {})
        self.assertEqual(made.status_code, 201)
        self.assertEqual(self.post_json(self.saved_url, {}).json()["id"], made.json()["id"])
        room = Room.objects.get(id=made.json()["id"])
        self.assertEqual((room.kind, room.retention_days), ("saved", None))      # never expires
        self.assertEqual(list(room.members.all()), [self.ali])
        other = self.post_json(self.saved_url, {}, client=self.as_owner())
        self.assertNotEqual(other.json()["id"], made.json()["id"])

    # --- profile photos
    def test_member_photo_roundtrip(self):
        address = url("api_member_photos", self.room)
        mine = {"key_id": self.key.id, "iv": b64(12), "ciphertext": b64(2000)}
        self.assertEqual(self.post_json(address, mine).status_code, 201)
        self.assertEqual(self.post_json(address, {**mine, "iv": b64(12)}).status_code, 201)   # replaced, still one row
        self.assertEqual(MemberPhoto.objects.filter(room=self.room).count(), 1)
        got = self.as_owner().get(address).json()
        self.assertEqual([p["username"] for p in got["photos"]], ["ali"])
        tags = {m["username"]: m["photo_tag"] for m in self.client.get(self.settings_url).json()["members"]}
        self.assertTrue(tags["ali"])
        self.assertEqual(tags["owner"], "")
        self.assertEqual(self.post_json(address, {"clear": True}).status_code, 200)
        self.assertEqual(MemberPhoto.objects.filter(room=self.room).count(), 0)

    def test_member_photo_is_checked(self):
        address = url("api_member_photos", self.room)
        ok = {"key_id": self.key.id, "iv": b64(12), "ciphertext": b64(2000)}
        self.assertEqual(self.post_json(address, {**ok, "key_id": self.key.id + 99}).status_code, 409)
        self.assertEqual(self.post_json(address, {**ok, "ciphertext": b64(40000)}).status_code, 400)
        self.assertEqual(self.post_json(address, {**ok, "iv": b64(5)}).status_code, 400)

    def test_new_group_key_drops_profile_photos(self):
        self.give_keys(self.owner, self.ali)
        MemberPhoto.objects.create(room=self.room, user=self.ali, iv=b64(12), ciphertext=b64(100))
        payload = {"check_iv": b64(12), "check_ciphertext": b64(48), "shares": [share("owner"), share("ali")]}
        reset = self.post_json(self.key_url, payload, client=self.as_owner())
        self.assertEqual(reset.status_code, 201)
        self.assertEqual(MemberPhoto.objects.filter(room=self.room).count(), 0)

    def test_backup_restores_private_chats_keys_and_photos(self):
        AccountKey.objects.create(user=self.ali, **account_key_payload())
        dm_id = self.new_dm()
        MemberPhoto.objects.create(room=self.room, user=self.ali, iv=b64(12), ciphertext=b64(100))
        from .owner import build_backup
        data = build_backup()
        self.assertEqual(data["version"], 4)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "b.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            call_command("restore_backup", path, replace=True, stdout=open(os.devnull, "w"))
        self.assertEqual(Room.objects.get(pair__isnull=False, kind="dm").members.count(), 2)
        self.assertTrue(AccountKey.objects.filter(user__username="ali").exists())
        self.assertEqual(MemberPhoto.objects.count(), 1)
        # an old (version 2) file is still readable
        old = {k: v for k, v in data.items() if k not in ("account_keys", "member_photos", "key_shares", "chat_requests")}
        old["version"] = 2
        for row in old["rooms"]:
            row.pop("kind"); row.pop("pair"); row.pop("owner")
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "o.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(old, handle)
            call_command("restore_backup", path, replace=True, stdout=open(os.devnull, "w"))
        self.assertEqual(Room.objects.filter(kind="group").count(), Room.objects.count())


class GroupTests(PrivateHelpers):
    """Making groups, locking the key for each member, adding, removing, leaving, deleting."""

    def make_group(self, client=None, names=("owner",), **extra):
        who = client or self.client
        me = "ali" if client is None else "owner"
        everyone = sorted(set(names) | {me})
        payload = {"name": "فامیل", "members": list(names), "check_iv": b64(12), "check_ciphertext": b64(48),
                   "shares": [share(n) for n in everyone], **extra}
        return self.post_json(self.groups_url, payload, client=who)

    def test_any_member_makes_a_group_and_owns_it(self):
        self.give_keys(self.ali, self.owner)
        made = self.make_group()
        self.assertEqual(made.status_code, 201)
        room = Room.objects.get(id=made.json()["id"])
        self.assertEqual((room.kind, room.owner, room.name), ("group", self.ali, "فامیل"))
        self.assertEqual(set(room.members.all()), {self.ali, self.owner})
        key = RoomKey.current(room)
        self.assertEqual(KeyShare.objects.filter(key=key).count(), 2)
        self.assertEqual(self.client.get(url("api_room_key", room)).json()["share"]["from"], "ali")
        self.assertTrue(self.client.get(url("api_settings", room)).json()["can_edit"])
        self.assertFalse(self.as_owner().get(url("api_settings", room)).json()["can_edit"])

    def test_a_group_needs_a_name_members_with_keys_and_matching_shares(self):
        self.give_keys(self.ali, self.owner)
        self.assertEqual(self.make_group(name="").status_code, 400)
        self.assertEqual(self.make_group(names=("owner", "bob")).status_code, 400)       # bob has no account key
        self.assertEqual(self.make_group(shares=[share("ali")]).status_code, 400)        # owner's share missing
        self.assertEqual(self.make_group(names=("ghost",)).status_code, 400)
        self.assertEqual(self.make_group(check_iv=b64(5)).status_code, 400)
        self.assertEqual(self.make_group(shares=[{**share("ali"), "ciphertext": b64(10)}, share("owner")]).status_code, 400)
        with override_settings(ROOM_MAX_MEMBERS=1):
            self.assertEqual(self.make_group().status_code, 400)
        with override_settings(MAX_ROOMS=1):
            self.assertEqual(self.make_group().status_code, 201)
            self.assertEqual(self.make_group().status_code, 400)
        self.assertEqual(Client().post(self.groups_url).status_code, 401)

    def test_owner_adds_people_with_their_locked_key(self):
        self.give_keys(self.ali, self.owner, self.bob)
        room = Room.objects.get(id=self.make_group().json()["id"])
        address = url("api_members", room)
        key = RoomKey.current(room)
        self.assertEqual(self.post_json(address, {"key_id": key.id, "add": [share("bob")]}, client=self.as_owner()).status_code, 403)
        self.assertEqual(self.post_json(address, {"key_id": key.id + 9, "add": [share("bob")]}).status_code, 409)
        added = self.post_json(address, {"key_id": key.id, "add": [share("bob")]})
        self.assertEqual((added.status_code, added.json()["added"]), (201, ["bob"]))
        self.assertIn(self.bob, room.members.all())
        bob = Client()
        bob.force_login(self.bob)
        self.assertEqual(bob.get(url("api_room_key", room)).json()["share"]["from"], "ali")
        # someone without an account key cannot be added
        carol = User.objects.create_user("carol", PASSWORD)
        self.assertEqual(self.post_json(address, {"key_id": key.id, "add": [share("carol")]}).status_code, 400)
        with override_settings(ROOM_MAX_MEMBERS=3):
            dave = User.objects.create_user("dave", PASSWORD)
            self.give_keys(dave)
            self.assertEqual(self.post_json(address, {"key_id": key.id, "add": [share("dave")]}).status_code, 400)

    def test_removing_someone_changes_the_key_and_clears_messages(self):
        self.give_keys(self.ali, self.owner, self.bob)
        room = Room.objects.get(id=self.make_group(names=("owner", "bob")).json()["id"])
        Message.objects.create(room=room, sender=self.ali, iv=b64(12), ciphertext=b64(272))
        old = RoomKey.current(room)
        proof = {"check_iv": b64(12), "check_ciphertext": b64(48)}
        done = self.post_json(url("api_room_key", room), {**proof, "remove": ["bob"], "shares": [share("ali"), share("owner")]})
        self.assertEqual(done.status_code, 201)
        self.assertNotEqual(RoomKey.current(room).id, old.id)
        self.assertEqual(Message.objects.filter(room=room).count(), 0)
        self.assertEqual(set(room.members.all()), {self.ali, self.owner})
        bob = Client()
        bob.force_login(self.bob)
        self.assertEqual(bob.get(url("api_room_key", room)).status_code, 404)
        # the owner cannot remove themselves this way
        again = self.post_json(url("api_room_key", room), {**proof, "remove": ["ali"], "shares": [share("owner")]})
        self.assertEqual(again.status_code, 400)

    def test_members_leave_but_the_owner_deletes(self):
        self.give_keys(self.ali, self.owner)
        room = Room.objects.get(id=self.make_group().json()["id"])
        address = url("api_members", room)
        self.assertEqual(self.post_json(address, {"leave": True}).status_code, 400)            # ali owns it
        left = self.post_json(address, {"leave": True}, client=self.as_owner())
        self.assertEqual(left.status_code, 200)
        self.assertEqual(set(room.members.all()), {self.ali})
        settings_url = url("api_settings", room)
        self.assertEqual(self.post_json(settings_url, {"delete": "nope"}).status_code, 400)
        self.assertEqual(self.post_json(settings_url, {"delete": "فامیل"}, client=self.as_owner()).status_code, 404)
        self.assertEqual(self.post_json(settings_url, {"delete": "فامیل"}).status_code, 200)
        self.assertFalse(Room.objects.filter(pk=room.pk).exists())

    def test_leaving_is_for_groups_only(self):
        room = Room.objects.get(id=self.new_dm())
        self.assertEqual(self.post_json(url("api_members", room), {"leave": True}).status_code, 400)


class ChannelTests(RoomTestCase):
    SAMPLE = {
        "now": {"temp": 12.5, "feels": 10.0, "humidity": 40, "wind": 7.0, "code": 1},
        "days": [{"date": "2026-11-30", "max": 15.0, "min": 5.0, "code": 3}],
    }

    def setUp(self):
        super().setUp()
        from . import channels
        self.channels = channels
        channels._cache.update(data=None, at=float("-inf"), failed_at=float("-inf"))
        self.address = reverse("chat:api_channel_tehran")

    def test_needs_login(self):
        self.assertEqual(Client().get(self.address).status_code, 401)

    def test_serves_and_caches_the_forecast(self):
        from unittest import mock
        with mock.patch.object(self.channels, "_fetch", return_value=self.SAMPLE) as fetch:
            first = self.client.get(self.address).json()
            self.client.get(self.address)
        self.assertEqual(fetch.call_count, 1)                         # the second answer came from the cache
        self.assertEqual((first["ok"], first["fresh"], first["now"]["temp"]), (True, True, 12.5))

    def test_serves_the_last_answer_when_the_service_is_down(self):
        from unittest import mock
        with mock.patch.object(self.channels, "_fetch", return_value=self.SAMPLE):
            self.client.get(self.address)
        self.channels._cache["at"] = float("-inf")                    # expired
        with mock.patch.object(self.channels, "_fetch", side_effect=OSError("blocked")) as fetch:
            stale = self.client.get(self.address).json()
            self.client.get(self.address)
        self.assertEqual((stale["ok"], stale["fresh"]), (True, False))
        self.assertEqual(fetch.call_count, 1)                         # it does not retry on every poll

    def test_503_when_there_never_was_an_answer(self):
        from unittest import mock
        with mock.patch.object(self.channels, "_fetch", side_effect=OSError("blocked")):
            self.assertEqual(self.client.get(self.address).status_code, 503)


class FreshStartTests(RoomTestCase):
    def test_needs_yes(self):
        from django.core.management import call_command
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command("fresh_start")

    def test_keep_accounts_empties_chats_only(self):
        from django.core.management import call_command
        from django.contrib.auth import get_user_model
        User = get_user_model()
        User.objects.create_user("plain", password="x-long-password-1")
        before = User.objects.count()
        call_command("fresh_start", "--yes", "--keep-accounts", stdout=__import__("io").StringIO())
        self.assertEqual(Room.objects.count(), 0)
        self.assertEqual(User.objects.count(), before)

    def test_full_reset_keeps_staff(self):
        from django.core.management import call_command
        from django.contrib.auth import get_user_model
        User = get_user_model()
        User.objects.create_user("plain2", password="x-long-password-1")
        User.objects.create_user("boss", password="x-long-password-1", is_staff=True)
        call_command("fresh_start", "--yes", stdout=__import__("io").StringIO())
        self.assertFalse(User.objects.filter(username="plain2").exists())
        self.assertTrue(User.objects.filter(username="boss").exists())


class EscapeChannelTests(RoomTestCase):
    def test_needs_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("chat:api_channel_escape")).status_code, 401)

    def test_list_for_a_member(self):
        data = self.client.get(reverse("chat:api_channel_escape")).json()
        self.assertEqual(len(data["rooms"]), 75)
        self.assertEqual(len(data["people"]), 6)
        for room in data["rooms"]:
            self.assertTrue(all(0 <= i < 6 for i in room["with"]))


class FeedChannelTests(RoomTestCase):
    def setUp(self):
        super().setUp()
        from . import channels
        self.channels = channels
        channels._market.reset()

    def test_need_login(self):
        self.client.logout()
        for name in ("api_channel_market",):
            self.assertEqual(self.client.get(reverse(f"chat:{name}")).status_code, 401)

    def test_market_is_cached_and_stale_when_down(self):
        from unittest import mock
        sample = {"coins": [{"id": "bitcoin", "usd": 90000.0, "change": 1.5}]}
        address = reverse("chat:api_channel_market")
        with mock.patch.object(self.channels, "_fetch_market", return_value=sample) as fetch:
            self.client.get(address)
            first = self.client.get(address).json()
        self.assertEqual((fetch.call_count, first["fresh"], first["coins"][0]["id"]), (1, True, "bitcoin"))
        self.channels._market.at = float("-inf")
        with mock.patch.object(self.channels, "_fetch_market", side_effect=OSError("blocked")):
            stale = self.client.get(address).json()
        self.assertEqual((stale["ok"], stale["fresh"]), (True, False))

    def test_weather_survives_air_failure(self):
        from unittest import mock
        weather = {"current": {"temperature_2m": 1, "apparent_temperature": 1, "relative_humidity_2m": 1, "wind_speed_10m": 1, "weather_code": 0},
                   "daily": {"time": ["2026-11-30"], "temperature_2m_max": [2], "temperature_2m_min": [0], "weather_code": [0]}}
        def fake(url, timeout=None):
            if "air-quality" in url:
                raise OSError("blocked")
            return weather
        with mock.patch.object(self.channels, "_get_json", side_effect=fake):
            data = self.channels._fetch()
        self.assertIsNone(data["air"])
        self.assertIsNone(data["days"][0]["aqi"])
